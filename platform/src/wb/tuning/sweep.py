"""Persist and measure a registered sweep using the campaign attempt executor."""

from dataclasses import replace
from fractions import Fraction
from functools import partial
import json
from statistics import median

from wb.benchmark.plan_io import file_record
from wb.benchmark.schedule import phases
from wb.campaign.backend import LiveBackend, entry_for
from wb.campaign.executor import Executor
from wb.campaign.protocol import (
    LIMITS, MAX_PROBES, PROBE_SECONDS, SEARCH_SECONDS, candidates, next_probe,
)
from wb.compliance_inputs import bind
from wb.runtime.entry import read_json
from wb.runtime.host import InvalidSetup
from wb.tuning.protocol import (
    CONFIRMATION_WARMUP_SECONDS, DEFAULT_SEED_RATE, FINAL_REPEATS, HOLD_SECONDS, MAX_STEP_DOWN_RATES,
    RATE_FLOOR, SHORT_WARMUP_SECONDS, STAGES, Capacity, Resources, baseline, contenders, plan_stage,
    select, setting_key,
)

MAX_COMMON_RATES = 3
EXTERNAL_LIMITS = LIMITS - {"unresolved"}


def measured_capacity(lower, observations):
    limits = set()
    external = {}
    failures = []
    for rate, classification, measurement, _ in observations:
        attribution = classification["attribution"]
        if attribution in LIMITS:
            limits.add(attribution)
        # A pass at a planning ceiling discloses the ceiling. It supplies no
        # evidence that the ceiling blocked the candidate at this offered rate.
        if classification["lower_bound"] or lower is None or rate <= lower:
            continue
        if classification["upper_bound"]:
            failures.append(rate)
        if attribution in EXTERNAL_LIMITS:
            external.setdefault(rate, set()).add(attribution)
        elif attribution == "unresolved":
            # Multiple external signals can leave attribution unresolved.
            validity = measurement.get("validityInputs", {})
            signals = set(validity.get("supporting", ()))
            if validity.get("generator"):
                signals.add("generator-limited")
            if signals:
                external.setdefault(rate, set()).update(signals)
    return Capacity(lower, tuple(sorted(limits)),
                    {rate: tuple(sorted(signals)) for rate, signals in external.items()},
                    min(failures, default=None))


def tuning_probe(ceiling, probes, elapsed, *, seed_rate=DEFAULT_SEED_RATE):
    if not probes and elapsed + PROBE_SECONDS <= SEARCH_SECONDS:
        return min(ceiling, seed_rate)
    # An external limit on the first offered rate still permits a lower
    # rate to demonstrate a common valid hold.
    if (probes and probes[-1].passed is None and not any(probe.passed for probe in probes)
            and len(probes) < MAX_PROBES and elapsed + PROBE_SECONDS <= SEARCH_SECONDS):
        rate = max(RATE_FLOOR, min(probe.rate for probe in probes) // 2)
        return rate if all(probe.rate != rate for probe in probes) else None
    return next_probe(ceiling, probes, elapsed)


class TuningBackend(LiveBackend):
    include_overload = False

    def program(self, slot):
        kind = slot["pass"].split("/", 1)[0]
        # A comparison probe uses the same first seed and ceiling as screening.
        probe = kind == "search" or (kind == "comparison" and slot["block"] == 0)
        seed, ceiling, _ = super().program(slot | {"pass": "search"} if probe else slot)
        seconds = PROBE_SECONDS if probe else HOLD_SECONDS
        warmup = CONFIRMATION_WARMUP_SECONDS if kind == "confirmation" else SHORT_WARMUP_SECONDS
        return seed, ceiling, phases(slot["rate"], seconds=seconds, warm_seconds=warmup)

    def validate_entry(self, entry, build):
        if entry.receipt or entry.registration["frozen"]:
            raise InvalidSetup("changes to the frozen configuration are refused")
        if build and entry.deployment_sha256(build) != self.manifest["deploymentSha256"]:
            raise InvalidSetup("deployed inputs differ from the registered sweep")

    def attempt_entry(self, slot):
        entry = entry_for(self.runtime, self.entries[slot["entry"]], slot["allocation"])
        _, identity = slot["pass"].split("/")
        return entry.with_tuning_values(self.state.milestone(f"configuration/{identity}")["values"])

    def bind_attempt(self, active, entry, build):
        configuration, provenance = bind(self.runtime, active, official=self.dataset, tuning_entry=entry, build=build)
        if configuration["deploymentSha256"] != self.manifest["deploymentSha256"]:
            raise InvalidSetup("running inputs differ from the registered tuning trial")
        return configuration, provenance

    def qualify_attempt(self, entry, configuration):
        return None


def evidence_refs(state, *, check_artifacts=False):
    """Read the ledger in execution order and verify the evidence it names."""
    rows = []
    for row in state.db.execute("SELECT * FROM attempts ORDER BY rowid"):
        if row["finished"] is None:
            raise InvalidSetup("the tuning sweep has an unfinished attempt")
        identity = row["id"]
        directory = state.directory / "attempts" / identity
        state.outcome(row)
        if check_artifacts:
            for name, checksum in read_json(directory / "evidence.json")["artifacts"].items():
                path = (directory / name).resolve()
                if not path.is_relative_to(directory) or file_record(path) != checksum:
                    raise InvalidSetup(f"tuning attempt {identity} has a changed artifact")
        rows.append({"id": row["id"], "slot": row["slot"], "replaces": row["replaces"],
                     "evidence": json.loads(row["evidence"])})
    return rows


class Sweep:
    def __init__(self, state, backend, session, **executor_options):
        self.state = state
        self.executor = Executor(state, backend, session, **executor_options)
        self.manifest = state.manifest
        self.entry, = self.manifest["entries"]
        self.allocation, = self.manifest["allocations"]
        self.registration = self.manifest["registration"]
        self.configurations = []
        self.screened = {}

    def register(self, stage, values, seed_rate):
        identity = len(self.configurations)
        config = {"id": identity, "stage": stage, "values": values, "seedRate": seed_rate}
        name = f"configuration/{identity}"
        existing = self.state.milestone(name)
        if existing is None:
            self.state.seal(name, config)
        elif existing != config:
            raise InvalidSetup("replanned tuning configuration differs from its retained inputs")
        self.configurations.append(config)
        return identity

    def observations(self, kind):
        return [self.observation(row) for row in self.state.slots(kind)]

    def observation(self, slot):
        attempts = self.state.attempts(slot["id"])
        if not attempts:
            return None
        last = attempts[-1]
        classification = self.state.outcome(last)
        directory = self.executor.attempt_path(last["id"])
        return (slot["rate"], classification, read_json(directory / "evidence.json"),
                read_json(directory / "inputs.json").get("configuration") if (directory / "inputs.json").is_file() else None)

    def screen(self, identity, ceiling, seed_rate):
        kind = f"search/{identity}"
        probes, _, _ = self.executor.search(
            self.entry, self.allocation, ceiling, kind=kind, choose_rate=partial(tuning_probe, seed_rate=seed_rate),
        )
        observations = [row for row in self.observations(kind) if row]
        for _, classification, _, _ in observations:
            if (classification["observed"] == "incomplete"
                    and "search_budget_exhausted" not in classification["reasons"]):
                raise InvalidSetup("a tuning probe exhausted its one infrastructure replacement")
        good = max((probe.rate for probe in probes if probe.passed), default=None)
        rates = candidates(ceiling, probes)
        if good == ceiling and len(rates) == 1 and ceiling > RATE_FLOOR:
            rates = (max(RATE_FLOOR, ceiling // 2), good)
        self.screened[identity] = (measured_capacity(good, observations), tuple(dict.fromkeys(rates)))

    def hold(self, identity, kind, block, rate):
        kind = f"{kind}/{identity}"
        slot = next((row for row in self.state.slots(kind) if (row["block"], row["rate"]) == (block, rate)), None)
        if slot is None:
            with self.state.db:
                slot = self.state.schedule(kind, block, self.entry, self.allocation, rate)
        self.executor.execute_slot(slot)
        return self.observation(slot)

    @staticmethod
    def valid_comparison(observation):
        classification = observation[1]
        return classification["lower_bound"] and classification["resource_medians"]

    def comparison_probes(self, tied, rate):
        probes = {identity: {row[0]: row for row in self.observations(f"search/{identity}") if row}
                  for identity in tied}
        passing = {identity: {rate: row for rate, row in rows.items() if self.valid_comparison(row)}
                   for identity, rows in probes.items()}
        shared = set.intersection(*(set(rows) for rows in passing.values()))
        if shared:
            rate = max(shared)
        else:
            missing = [identity for identity in tied if rate not in passing[identity]]
            if len(missing) != 1 or rate in probes[missing[0]]:
                return None
            identity, = missing
            probe = self.hold(identity, "comparison", 0, rate)
            if probe[1]["observed"] == "incomplete":
                raise InvalidSetup("a comparison probe exhausted its one infrastructure replacement")
            if not self.valid_comparison(probe):
                return None
            passing[identity][rate] = probe
        return rate, {identity: rows[rate] for identity, rows in passing.items()}

    def choose(self, capacities, *, confirmation=None):
        tied = contenders(capacities)
        if len(tied) < 2:
            return select(tied), None
        rate = min(capacities[identity].rate for identity in tied)
        probes = self.comparison_probes(tied, rate) if confirmation is None else None
        if probes is not None:
            rate, observations = probes
            common = self.resources({identity: [row] for identity, row in observations.items()})
        else:
            for _ in range(MAX_COMMON_RATES):
                common = self.common_resources(tied, rate, confirmation)
                if common is not None or rate == RATE_FLOOR:
                    break
                rate = max(RATE_FLOOR, rate // 2)
        if common is None:
            raise InvalidSetup("tuning configurations have no common valid comparison within the registered budget")
        comparison = {
            "rate": rate,
            "reasons": {str(identity): reason for identity, reason in tied.items()},
            "resources": {str(identity): {
                "cpuMicrosecondsPerCompletion": str(result.cpu_per_completion) if result.cpu_per_completion is not None else None,
                "peakBytes": result.peak_bytes,
            } for identity, result in common.items()},
        }
        if probes is not None:
            comparison["probeAttempts"] = {str(identity): row[2]["attempt"]["id"] for identity, row in observations.items()}
        return select(tied, common), comparison

    def common_resources(self, tied, rate, confirmation):
        if confirmation is None:
            holds = {}
            for identity in tied:
                row = self.hold(identity, "comparison", 1, rate)
                if row[1]["observed"] == "incomplete":
                    raise InvalidSetup("a common-rate hold exhausted its one infrastructure replacement")
                if not self.valid_comparison(row):
                    # This rate cannot compare the group. Save the remaining
                    # contenders' holds for the next common rate.
                    return None
                holds[identity] = [row]
            return self.resources(holds)

        # Reuse confirmation only when all finalists have holds at this rate,
        # so their resource comparisons use the same warm-up and seeds.
        if all(rate in confirmation[identity] for identity in tied):
            holds = {identity: confirmation[identity][rate] for identity in tied}
        else:
            holds = self.repeated_holds({identity: (rate,) for identity in tied}, "tiebreak")
            holds = {identity: by_rate[rate] for identity, by_rate in holds.items()}
        if not all(self.valid_comparison(row) for rows in holds.values() for row in rows):
            return None
        return self.resources(holds)

    @staticmethod
    def resources(holds):
        common = {}
        for identity, rows in holds.items():
            metrics = []
            for _, classification, measurement, _ in rows:
                correct = measurement["phases"]["hold"]["pooled"]["correct"]
                resources = measurement["resources"]
                cpu = resources.get("cpuMicroseconds")
                metrics.append(Resources(
                    Fraction(cpu, correct) if cpu is not None and correct else None,
                    resources["peakBytes"] if classification["memory_peak"] else None,
                ))
            cpu = [item.cpu_per_completion for item in metrics if item.cpu_per_completion is not None]
            memory = [item.peak_bytes for item in metrics if item.peak_bytes is not None]
            common[identity] = Resources(
                median(cpu) if len(cpu) == len(metrics) else None,
                max(memory) if len(memory) == len(metrics) else None,
            )
        return common

    def repeated_holds(self, rates, kind):
        holds = {identity: {rate: [] for rate in by_rate} for identity, by_rate in rates.items()}
        identities = tuple(holds)
        for block in range(1, FINAL_REPEATS + 1):
            order = reversed(identities) if kind == "confirmation" and block % 2 == 0 else identities
            for identity in order:
                for rate in holds[identity]:
                    holds[identity][rate].append(self.hold(identity, kind, block, rate))
        if any(row[1]["observed"] == "incomplete" for by_rate in holds.values()
               for rows in by_rate.values() for row in rows):
            raise InvalidSetup(f"a tuning {kind} hold exhausted its one infrastructure replacement")
        return holds

    def confirmation_results(self, holds):
        results, brackets = {}, {}
        for identity, by_rate in holds.items():
            passing, failing = [], []
            for rate, repeated in by_rate.items():
                classifications = [result for _, result, _, _ in repeated]
                if all(result["lower_bound"] for result in classifications):
                    passing.append(rate)
                elif all(result["determinate"] for result in classifications):
                    failing.append(rate)
            lower = max(passing, default=None)
            upper = min((rate for rate in failing if lower is None or rate > lower), default=None)
            confirmed = measured_capacity(lower, (row for rows in by_rate.values() for row in rows))
            # Include screening limits in disclosure. Only confirmation can
            # establish what blocked the higher rate in the final comparison.
            limits = tuple(sorted(set(confirmed.limits).union(self.screened[identity][0].limits)))
            results[identity] = replace(confirmed, limits=limits)
            brackets[str(identity)] = {
                "lower": lower, "upper": upper,
                "width": upper - lower if lower is not None and upper is not None else None,
                "upperOpenReasons": (list(confirmed.limits) or ["no-confirmed-higher-failure"]) if upper is None else None,
            }
        return results, brackets

    def confirm(self, finalists):
        rates = {identity: self.screened[identity][1] for identity in finalists}
        holds = self.repeated_holds(rates, "confirmation")
        results, brackets = self.confirmation_results(holds)
        if not finalists or any(result.rate is not None for result in results.values()):
            return results, brackets, holds

        # Short probes cannot establish the lower bound. A passing long
        # comparison can guide the next offer, which gets fresh repeats.
        lowest = min(rate for by_rate in rates.values() for rate in by_rate)
        supported = [row[0] for identity in finalists
                     for row in self.observations(f"comparison/{identity}")
                     if row and row[2]["condition"]["block"] != 0
                     and row[0] < lowest and row[1]["lower_bound"]]
        rate = max(supported, default=max(RATE_FLOOR, lowest // 2))
        # Reserve the last offer for the floor even with a wide bracket.
        for step in range(MAX_STEP_DOWN_RATES):
            if step == MAX_STEP_DOWN_RATES - 1:
                rate = RATE_FLOOR
            lower_holds = self.repeated_holds(dict.fromkeys(finalists, (rate,)), "confirmation")
            for identity in finalists:
                holds[identity].update(lower_holds[identity])
            results, brackets = self.confirmation_results(holds)
            if rate == RATE_FLOOR or any(result.rate is not None for result in results.values()):
                break
            rate = max(RATE_FLOOR, rate // 2)
        return results, brackets, holds

    def run(self):
        complete = self.state.milestone("sweep")
        if complete is not None:
            return complete
        self.executor.recover()
        ceiling = min(block["effective"] for block in self.state.milestone("stock"))
        carried = baseline(self.registration)
        current = None
        stages = []
        for stage in ("baseline", *STAGES):
            new, alternatives = [], []
            seed_rate = self.manifest["baselineSeedRate"] if stage == "baseline" else DEFAULT_SEED_RATE
            if current is not None:
                seed_rate = self.screened[current][0].rate
            seed_rate = min(ceiling, seed_rate)
            known = {setting_key(config["values"]): config["id"] for config in self.configurations}
            for values in plan_stage(self.registration, stage, carried, ()):
                identity = known.get(setting_key(values))
                if identity is None:
                    identity = self.register(stage, values, seed_rate)
                    self.screen(identity, ceiling, seed_rate)
                    new.append(identity)
                alternatives.append(identity)
            group = {key: self.screened[key][0] for key in ([current] if current is not None else []) + alternatives}
            if group:
                current, comparison = self.choose(group)
                if current is not None:
                    carried = self.configurations[current]["values"]
                stages.append({"stage": stage, "new": new, "carried": current, "comparison": comparison})

        pool = {key: result for key, (result, _) in self.screened.items()}
        finalists = []
        shortlist = []
        for _ in range(2):
            identity, comparison = self.choose(pool)
            if identity is None:
                break
            shortlist.append(comparison)
            finalists.append(identity)
            del pool[identity]
        confirmed, brackets, holds = self.confirm(finalists)
        selected, comparison = self.choose(confirmed, confirmation=holds)
        if selected is None:
            if finalists:
                limits = sorted({limit for result in confirmed.values() for limit in result.limits})
                detail = f" ({', '.join(limits)})" if limits else ""
                raise InvalidSetup(f"no tuning configuration confirmed a sustainable rate at the 1/s floor{detail}")
            raise InvalidSetup("no tuning configuration confirmed a sustainable rate")
        measured = self.selected_inputs(selected)
        summary = {
            "formatVersion": self.manifest["tuningVersion"], "sweepId": self.manifest["id"],
            "plan": self.manifest, "configurations": self.configurations, "stages": stages,
            "screening": {str(key): result.record() | {"confirmationRates": rates}
                          for key, (result, rates) in self.screened.items()},
            "finalists": finalists, "shortlistComparisons": shortlist,
            "confirmed": {str(key): result.record() for key, result in confirmed.items()},
            "confirmationBrackets": brackets,
            "finalComparison": comparison, "selected": selected, "selectedInputs": measured,
            "attempts": evidence_refs(self.state),
        }
        self.state.seal("sweep", summary)
        return self.state.milestone("sweep")

    def selected_inputs(self, identity):
        measured = None
        for prefix in ("search", "comparison", "confirmation", "tiebreak"):
            for row in self.observations(f"{prefix}/{identity}"):
                if row and row[3]:
                    if measured is not None and measured != row[3]:
                        raise InvalidSetup("selected tuning configuration had different deployed inputs between attempts")
                    measured = row[3]
        if measured is None:
            raise InvalidSetup("selected tuning configuration is missing its measured inputs")
        return measured
