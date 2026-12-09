"""Bind the campaign schedule to the real runtime, workload and observers."""

from contextlib import ExitStack, contextmanager
from functools import cached_property
import os
from pathlib import Path
from shutil import copyfile, disk_usage, rmtree
import signal
import time

from wb.benchmark.calibration import calibrate, load_observation, tier
from wb.benchmark.catalog import Catalog
from wb.benchmark.observations import NS, Trace
from wb.benchmark.plan_io import encode, open_plan, seal_capacity
from wb.benchmark.planner import Planner, StockError
from wb.benchmark.reconcile import reconcile
from wb.benchmark.runner import pinned, run_attempt
from wb.benchmark.schedule import phases, rate_tenths
from wb.benchmark.tokens import install_block, read_block, write_block
from wb.campaign.environment import fingerprint, preflight
from wb.campaign.executor import SearchDeadline
from wb.campaign.measurement import (
    application_resources, foreground_evidence, queue_evidence, recovery_time, validation_errors,
)
from wb.campaign.protocol import PROBE_SECONDS, classify
from wb.campaign.qualifications import retained_pass
from wb.campaign.snapshots import CANONICAL_BYTES, RESERVE_BYTES, SnapshotCache, next_session, remaining_evidence, session_name
from wb.campaign.state import write_record
from wb.campaign.telemetry import (
    DeletionProbe, Observer, Observers, collector_affinity, drain_queue, host_violations, supporting_limits,
)
from wb.compliance import locked_ledger
from wb.compliance_inputs import bind, committed_checkout
from wb.runtime.cgroups import ALLOCATIONS, check_host_policy, cpu_set
from wb.runtime.entry import Entry, read_json
from wb.runtime.host import InvalidSetup, check_ports, docker, inspect, remove_containers
from wb.runtime.lifecycle import transition_lock
from wb.runtime.services import Services, digest_file, verify_image, workload_k6_pins
from wb.runtime.snapshots import shared_directory


def generator_name(attempt):
    return f"wb-campaign-k6-{attempt['id']}"


def entry_for(runtime, relative, allocation):
    return Entry(runtime.root, runtime.root / relative, allocation, runtime.state, runtime.pins)


def calibration_input(root, path, tools=None):
    calibration = read_json(path)
    if calibration["version"] != 1 or calibration["provisional"] is not False or not calibration["host"]:
        raise InvalidSetup("provide confirmed generator calibration with host and tool bindings")
    ceiling = rate_tenths(calibration["ceiling"])
    clean = sorted({rate_tenths(rate) for rate in calibration["cleanRates"]})
    if not clean or ceiling != clean[-1]:
        raise InvalidSetup("generator ceiling is inconsistent with the clean calibration rates")
    for rate in clean:
        matching = [hold for hold in calibration["holds"] if rate_tenths(hold["rate"]) == rate]
        if len(matching) < 2 or any(not hold["deliveryClean"] or not hold["initialHost"]["idle"]
                                    or hold["scheduled"] != rate * 30 for hold in matching):
            raise InvalidSetup("each accepted calibration rate needs two clean five-minute holds")
    if tools:
        _, pins = pinned(root, tools, "k6-wb")
        pinned(root, tools, "wb-fixture")
        if calibration["k6Sha256"] != pins["binarySha256"] or calibration["fixtureSha256"] != pins["fixtureSha256"]:
            raise InvalidSetup("generator calibration is for different pinned tools")
    return calibration, ceiling, clean


def stock_ceiling(catalog, seed, generator, *, include_overload=True):
    """Find a legal rate on the same 0.1/s grid."""
    def legal(rate):
        try:
            Planner(catalog, seed).plan(phases(rate))
            if include_overload:
                Planner(catalog, seed).plan(phases(rate, overload=True, ceiling=min(generator, rate)))
        except StockError:
            return False
        return True

    if not legal(10):
        raise InvalidSetup("the dataset cannot support the minimum legal rate for this block")
    lower, upper = 10, min(500, generator)
    while legal(upper):
        lower = upper
        if lower == generator:
            return lower
        upper = min(generator, upper * 2)
    while upper - lower > 1:
        middle = (lower + upper) // 2
        if legal(middle):
            lower = middle
        else:
            upper = middle
    return lower


@contextmanager
def search_deadline(seconds):
    if seconds is None:
        yield
        return

    def expired(*_):
        raise SearchDeadline

    earlier = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, earlier)


class LiveBackend:
    include_overload = True

    def __init__(self, state, runtime, tools, session, calibration=None):
        self.state = state
        self.runtime = runtime
        self.tools = tools
        self.manifest = state.manifest
        self.session = session
        self.directory = state.directory
        self.entries = self.manifest["entries"]
        self.dataset = self.manifest["dataset"]
        self.bundle = Path(self.manifest["bundle"])
        self.calibration_path = Path(self.manifest["calibration"]["path"])
        self.refreshed_calibration = calibration
        self.snapshots = (SnapshotCache(self.directory, runtime, self.dataset, self.bundle, self.manifest["disk"])
                          if "disk" in self.manifest else None)

    def validate_entry(self, entry, build):
        key = f"{entry.id}/{entry.allocation}"
        if entry.freeze_reference() != self.manifest.get("frozen", {}).get(key):
            raise InvalidSetup("frozen configuration differs from the campaign plan")

    def attempt_entry(self, slot):
        return entry_for(self.runtime, self.entries[slot["entry"]], slot["allocation"])

    def bind_attempt(self, active, entry, build):
        return bind(self.runtime, active, official=self.dataset, entry=entry, build=build)

    def qualify_attempt(self, entry, configuration):
        with locked_ledger() as (ledger, _):
            qualified = retained_pass(ledger, entry, entry.allocation, self.dataset, configuration)
            if qualified != self.manifest["qualified"][f"{entry.id}/{entry.allocation}"]:
                raise InvalidSetup("running configuration differs from its pinned qualifying Small pass")
        return qualified

    @cached_property
    def catalog(self):
        if digest_file(self.bundle / "manifest.json") != self.dataset["manifestSha256"]:
            raise InvalidSetup("campaign bundle manifest differs from its official dataset revision")
        return Catalog(self.bundle)

    def establish_stock(self, ceiling):
        evidence = self.state.milestone("stock")
        if evidence is None:
            evidence = []
            for block in self.manifest["blocks"]:
                stock = stock_ceiling(self.catalog, int(block["seed"]), ceiling, include_overload=self.include_overload)
                evidence.append({"block": block["id"], "seed": block["seed"], "generator": ceiling, "stock": stock,
                                 "effective": min(ceiling, stock)})
            self.state.seal("stock", evidence)
        return evidence

    def session_preflight(self, recheck=None):
        if committed_checkout(self.runtime.root) != self.manifest["commit"]:
            raise InvalidSetup("resume with the committed checkout used to plan this campaign")
        verify_image(workload_k6_pins(self.runtime.root)["goImage"])
        original, ceiling, rates = calibration_input(self.runtime.root, self.calibration_path, self.tools)
        calibration = original
        calibration_path = self.calibration_path
        if self.refreshed_calibration:
            calibration_path = self.refreshed_calibration.resolve()
            calibration, refreshed_ceiling, _ = calibration_input(self.runtime.root, calibration_path, self.tools)
            if refreshed_ceiling < ceiling:
                raise InvalidSetup("the refreshed calibration must support the sealed campaign ceiling")
        planned_sha = digest_file(self.calibration_path)
        if planned_sha != self.manifest["calibration"]["sha256"]:
            raise InvalidSetup("confirmed calibration differs from the planned evidence")
        current = fingerprint()
        if calibration["host"] != current:
            raise InvalidSetup("host configuration or boot changed; repeat confirmed calibration and resume with --calibration")
        self.host_fingerprint = current
        check_host_policy()
        if self.snapshots:
            self.snapshots.recover()
            name = next_session(self.state)
            minimum = self.enter_snapshot_session(name)
            self.reserve = self.snapshots.reserve
            environment = preflight(self.directory, minimum, runtime_state=self.runtime.state)
            environment["snapshotSession"] = name
            environment["requiredFreeBytes"] = minimum
        else:
            self.reserve = RESERVE_BYTES
            canonical = shared_directory(self.runtime, self.dataset["scale"], self.dataset["revision"], False) / "canonical"
            minimum = self.reserve + (0 if canonical.is_dir() else CANONICAL_BYTES)
            environment = preflight(self.directory, minimum, runtime_state=self.runtime.state)
        self.establish_stock(ceiling)
        with transition_lock(wait=60):
            check_ports()
            for prior in (self.directory / "sessions").glob("*/calibration/*-*"):
                if len(prior.parent.parent.name) != 24 or not all(
                    part.isdecimal() for part in prior.name.split("-")
                ):
                    continue
                name = f"wb-campaign-recheck-{prior.parent.parent.name}-{prior.name}"
                if inspect(name):
                    docker("rm", "--force", name)
        session_path = self.directory / "sessions" / self.session
        receipt = session_path / "calibration/calibration.json"
        session_path.mkdir(mode=0o700, parents=True)
        # Repeat one short hold at each previously accepted tier's highest rate.
        by_tier = {tier(rate): rate for rate in rates}
        seed = int(self.manifest["seed"])
        calibration_sha = digest_file(calibration_path)
        binding = (self.session, current, planned_sha, calibration_sha, seed, by_tier)
        if recheck is None:
            idle = load_observation()
            if not idle["idle"]:
                raise InvalidSetup("benchmark host is busy at preflight")
            write_record(session_path / "environment.json", environment | {"idleCheck": idle})
            measured = calibrate(self.runtime.root, receipt.parent, self.tools, list(by_tier.values()),
                                 seed=seed, seconds=30, repeat=1, confirmed=False,
                                 container_prefix=f"wb-campaign-recheck-{self.session}")
            if (sorted(rate_tenths(rate) for rate in measured["cleanRates"]) != sorted(by_tier.values())
                    or fingerprint() != current):
                raise InvalidSetup("session calibration recheck failed")
            recheck = binding, receipt, digest_file(receipt), idle
        else:
            original_binding, source, checksum, idle = recheck
            if original_binding != binding:
                raise InvalidSetup("host, calibration or workload seed changed during the session")
            receipt.parent.mkdir(mode=0o700)
            copyfile(source, receipt)
            if digest_file(receipt) != checksum:
                raise InvalidSetup("session calibration recheck receipt changed")
            write_record(session_path / "environment.json", environment | {
                "idleCheck": idle, "recheckSource": os.path.relpath(source, session_path),
            })
        self.session_evidence = {
            "environmentSha256": digest_file(session_path / "environment.json"),
            "calibrationSha256": calibration_sha,
            "plannedCalibrationSha256": planned_sha,
            "recheckSha256": recheck[2],
        }
        return recheck

    def release_snapshots(self):
        if self.snapshots:
            self.snapshots.recover()
            self.snapshots.enter(None)

    def enter_snapshot_session(self, name):
        if name is not None and self.snapshots.session != name:
            return self.snapshots.enter(name, evidence=remaining_evidence(self.state, name))
        return self.snapshots.enter(name)

    def program(self, slot):
        block = slot["block"] or 1
        stock = self.state.milestone("stock")
        kind = slot["pass"].split("/", 1)[0]
        if kind == "search":
            chosen = min(stock, key=lambda item: item["effective"])
        else:
            chosen = stock[block - 1]
        rate = slot["rate"]
        overload = kind == "overload"
        seconds = {"search": PROBE_SECONDS, "reference": 180, "comparison": 180}.get(kind, 300)
        program = phases(rate, seconds=seconds, overload=overload, ceiling=chosen["effective"])
        return int(self.manifest["blocks"][block - 1]["seed"]), chosen, program

    def prepare(self, slot):
        seed, ceiling, program = self.program(slot)
        entry = self.attempt_entry(slot)
        if self.snapshots:
            self.enter_snapshot_session(session_name(slot))
        # Reuse one sealed workload for all entries and allocations with the
        # same block seed, phases and rates.
        name = "-".join((str(seed), *(f"{phase.name}.{phase.tenths}.{phase.seconds}" for phase in program)))
        path = self.directory / "plans" / name
        if path.exists():
            plan = open_plan(path)
        else:
            dataset = {key: self.dataset[key] for key in ("scale", "revision", "manifestSha256")}
            plan = seal_capacity(self.runtime.root, path, seed, dataset, program, self.catalog, compress=True)
        tokens = self.directory / "private" / f"{seed}.json"
        tokens.parent.mkdir(mode=0o700, exist_ok=True)
        if tokens.exists():
            try:
                read_block(tokens, required=plan["users"], minimum=600)
            except ValueError:
                tokens.unlink()
        if not tokens.exists():
            users = {str(member["user"]) for org in self.catalog.orgs.values()
                     for members in org.role.values() for member in members}
            write_block(tokens, users)
        if self.snapshots and digest_file(self.bundle / "manifest.json") != self.dataset["manifestSha256"]:
            raise InvalidSetup("campaign bundle manifest changed")
        if fingerprint() != self.host_fingerprint or disk_usage(self.directory).free < self.reserve:
            raise InvalidSetup("host configuration or disk headroom changed during the session")
        with transition_lock(wait=60):
            check_ports()
            if self.runtime.active.exists():
                raise InvalidSetup("campaign runtime state is already in use")
            build = entry.built_images()
            self.validate_entry(entry, build)
            if not self.snapshots:
                self.runtime.prepare(entry, scale=self.dataset["scale"], revision=self.dataset["revision"],
                                     bundle=self.bundle, expected=self.dataset["manifestSha256"],
                                     build=build, verify=False)
        snapshot = self.snapshots.prepare(entry, build) if self.snapshots else None
        self.prepared = entry, build, path, plan, tokens, ceiling, snapshot

    def cleanup(self, attempt, directory):
        name = generator_name(attempt)
        with transition_lock(wait=60):
            if inspect(name):
                docker("rm", "--force", name)
            for staging in (directory / "arrival").glob(".wb-run-plan-*"):
                rmtree(staging)
            identity = attempt["id"]
            if self.runtime.active.exists():
                active = read_json(self.runtime.active)
                if active["id"] == identity:
                    self.runtime.finish(active)
            else:
                # Volumes can survive a power loss even if the active
                # pointer was lost. Labels are tied to the committed ID.
                remove_containers(identity)
                Services(identity, directory, self.runtime.pins, False, None).remove_volumes()
            runtime_artifacts = self.runtime.state / "attempts" / identity
            for filename in ("restore.json", "cgroups-before-warmup.json", "cgroups-before-teardown.json",
                             "teardown.json"):
                path = runtime_artifacts / filename
                if path.is_file() and not (directory / filename).exists():
                    data = read_json(path)
                    if filename == "teardown.json":
                        data.pop("error", None)
                    write_record(directory / filename, data)

    def measure(self, slot, attempt, directory, *, max_seconds=None):
        with search_deadline(max_seconds):
            return self.measure_attempt(slot, attempt, directory)

    def measure_attempt(self, slot, attempt, directory):
        entry, build, path, plan, tokens, ceiling, campaign_snapshot = self.prepared
        write_record(directory / "plan-reference.json", {
            "plan": str(path.relative_to(self.directory)), "planSha256": plan["sha256"],
        })
        with transition_lock(wait=60):
            self.runtime.start(entry, scale=self.dataset["scale"], revision=self.dataset["revision"], owner=attempt["id"],
                               campaign_snapshot=campaign_snapshot, build=build)
            active = read_json(self.runtime.active)
            snapshot = Path(active["snapshot"])
            configuration, provenance = self.bind_attempt(active, entry, build)
        qualified = self.qualify_attempt(entry, configuration)
        services = self.runtime.service_runtime(active, read_json(snapshot / "credentials.json"))
        output = directory / "arrival"
        store = services.object_store()
        write_record(directory / "inputs.json", {
            "plan": str(path.relative_to(self.directory)), "planSha256": plan["sha256"], "qualification": qualified,
            "configuration": configuration, "provenance": provenance, "session": self.session_evidence, "ceiling": ceiling,
        })
        install_block(services.database(), tokens)
        name = generator_name(attempt)
        observers = Observers(self.runtime, entry, build, active, services, directory, name)
        deletion = DeletionProbe(path, plan, output, store)
        deletions = Observer(directory / "deletions.jsonl", deletion.sample, 1)
        drain_end = None
        drain_start = None
        fresh_queue = final_queue = None

        with deletion.pool, ExitStack() as sampling:
            for observer in (observers.resources, observers.queue, observers.counters, deletions):
                sampling.enter_context(observer)

            def drain(exit_code):
                nonlocal drain_start, drain_end, fresh_queue, final_queue
                if exit_code:
                    sampling.close()
                    return
                last = plan["phases"][-1]
                anchor = Trace(output, last).anchor
                if not anchor:
                    sampling.close()
                    return
                drain_start = anchor + last["seconds"] * NS
                try:
                    with collector_affinity():
                        fresh_queue, final_queue = drain_queue(drain_start, observers.sample_queue, observers.queue)
                    # Drain may finish before the next one-second tick.
                    deletions.sample_on_stop = True
                finally:
                    drain_end = final_queue["finishedUnixNS"] if final_queue else time.time_ns()
                    sampling.close()

            receipt = run_attempt(self.runtime.root, path, output, self.tools, "http://127.0.0.1:18080", block=tokens,
                                  container_name=name, after_execution=drain)
        if receipt["exitCode"] in (130, 143, -2, -15):
            return classify(interrupted=True), {"partial": True}
        if receipt["exitCode"]:
            return classify(invalid=("generator_execution_incomplete",)), {"partial": True}

        with collector_affinity():
            metrics = {phase["id"]: foreground_evidence(path, output, phase,
                                                        compressed=plan.get("compression") == "gzip")
                       for phase in plan["phases"]}
            with (directory / "effects.jsonl").open("x", encoding="utf-8") as events:
                effects = reconcile(path, output, snapshot / "dataset-manifest.json", services.database(), store,
                                    deletion_times=deletion.done, deletion_present=deletion.present,
                                    observe=lambda row: events.write(encode(row)))
        write_record(directory / "reconciliation.json", effects)
        queue_samples = observers.queue.rows
        if fresh_queue is not None:
            write_record(directory / "drain-queue.jsonl", fresh_queue)
            queue_samples = [*queue_samples, fresh_queue]
        queue = queue_evidence(queue_samples, metrics, effects, final_queue is not None)
        invalid, generator = validation_errors(receipt)
        samples = observers.resources.rows
        invalid += host_violations(samples)
        if (any(observer.failed for observer in (observers.resources, observers.counters, observers.queue, deletions))
                or not queue["coverage"] or not drain_end or len(observers.counters.rows) < 2
                or any(right["monotonicNS"] - left["monotonicNS"] > 2 * NS for left, right in zip(samples, samples[1:]))):
            invalid.append("missing_required_telemetry")
        if effects["errors"].get("deletion_latency_unobserved"):
            invalid.append("missing_deletion_telemetry")
        independent_failure = any(
            not (inspect(container) or {}).get("Running") for container in
            (active["ingress"], active["web"], *active["workers"])
        )
        independent_failure |= bool(samples and (
            samples[-1]["groups"]["application"]["memoryEvents"]["oom_kill"]
            > samples[0]["groups"]["application"]["memoryEvents"]["oom_kill"]
        ))
        if not independent_failure:
            self.runtime.check_resources(active, "before-teardown")
        overload = slot["pass"] == "overload"
        scored = metrics["overload_base" if overload else "hold"]
        did_pass = scored["pooled"]["passed"] and scored["finalMinute"]["passed"]
        drops = any(phase["pooled"]["drops"] for phase in metrics.values())
        cpu_count = len(cpu_set(ALLOCATIONS[entry.allocation][0]))
        scored_samples = [row for row in samples if scored["utcAnchorUnixNS"] is not None
                          and scored["utcAnchorUnixNS"] <= row["unixNS"] <= drain_end] if drain_end else []
        supporting = supporting_limits(scored_samples, observers.counters.rows, cpu_count) if (
            not did_pass or not queue["passed"]) else ()
        limit = None
        if slot["pass"].split("/", 1)[0] in ("search", "confirmation", "comparison", "tiebreak") and slot["rate"] == ceiling["effective"]:
            limit = "stock-limited" if ceiling["stock"] < ceiling["generator"] else "generator-limited"
        recovery = recovery_time(metrics, observers.queue.rows, queue) if overload else None
        if overload:
            did_pass &= recovery is not None
        resources = application_resources(scored_samples)
        preceding = next((row for row in reversed(samples) if scored["utcAnchorUnixNS"] is not None
                          and row["unixNS"] < scored["utcAnchorUnixNS"]), None)
        resources["phasePeakEstablished"] = bool(preceding and scored_samples and (
            resources["peakBytes"] > preceding["groups"]["application"]["memoryPeakBytes"]
            or resources["peakBytes"] == max(row["groups"]["application"]["memoryCurrentBytes"]
                                            for row in scored_samples)))
        validity_inputs = {
            "invalid": invalid, "foreground": did_pass, "queue": queue["passed"], "drops": drops,
            "generator": generator, "supporting": supporting, "ceiling": limit, "overload": overload,
            "independent_entry_failure": independent_failure, "peak_established": resources["phasePeakEstablished"],
        }
        measurement = {
            "phases": metrics, "queue": queue, "resources": resources, "validityInputs": validity_inputs,
            "phaseBoundaries": {"restoreStartToReady": active["restore"]["restoreToReadySeconds"],
                                "drainStartUnixNS": drain_start, "drainEndUnixNS": drain_end},
        }
        if overload:
            upper = self.state.milestone("overload")[f"{entry.id}/baseline"]["upper"]
            spike = rate_tenths(next(phase["rate"] for phase in plan["phases"] if phase["id"] == "overload_spike"))
            measurement["overload"] = {"recoverySeconds": recovery, "spikeConfirmed": upper is not None and spike >= upper}
        return classify(**validity_inputs), measurement
