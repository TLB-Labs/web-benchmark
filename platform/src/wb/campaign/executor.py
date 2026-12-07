"""Drive a persisted campaign with an injected attempt backend and clock."""

from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime
from functools import partial
import signal
import time
from traceback import walk_tb

from wb.campaign.protocol import (
    CLASSIFIER_VERSION, INTERRUPTED, INVALID, MAX_PROBES, PROBE_SECONDS, SEARCH_SECONDS, VERSION,
    Classification, Probe, candidates,
    classify, confirmation, next_probe, replacement_allowed, shuffled,
)
from wb.campaign.state import artifact_records, utc_now, write_record
from wb.runtime.entry import read_json
from wb.runtime.host import InvalidSetup, RuntimeFailure


@contextmanager
def interrupt_on_termination():
    def interrupt(*_):
        raise KeyboardInterrupt

    prior = signal.signal(signal.SIGTERM, interrupt)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, prior)


class SearchDeadline(RuntimeError):
    """The current search exhausted its active measurement budget."""


class Executor:
    def __init__(self, state, backend, session, *, clock=time.monotonic):
        self.state = state
        self.directory = state.directory
        self.manifest = state.manifest
        self.backend = backend
        self.session = session
        self.clock = clock

    def attempt_path(self, identity):
        return self.directory / "attempts" / identity

    def finish(self, slot, attempt, directory, classification, detail, elapsed):
        evidence = directory / "evidence.json"
        program = slot["pass"]
        block = slot["block"] or 1
        if program == "search":
            ceiling = min(row["effective"] for row in self.state.milestone("stock"))
            detail = detail | {"searchSeed": self.search_seed(slot["entry"], slot["allocation"], ceiling)}
        write_record(evidence, {
            "formatVersion": 1, "protocolVersion": VERSION, "classifierVersion": CLASSIFIER_VERSION,
            "campaignId": self.manifest["id"], "attempt": attempt, "condition": slot,
            "workloadSeed": self.manifest["blocks"][block - 1]["seed"], "executionGroup": program,
            "finishedAt": utc_now(), "wallSeconds": elapsed, "classification": classification.record(),
            "artifacts": artifact_records(directory), **detail,
        })
        self.state.finish(attempt, evidence, classification)

    def recover(self):
        for attempt in self.state.unfinished():
            directory = self.attempt_path(attempt["id"])
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            last_artifact = max((path.stat().st_mtime for path in directory.rglob("*") if path.is_file()),
                                default=datetime.fromisoformat(attempt["started"]).timestamp())
            self.backend.cleanup(attempt, directory)
            evidence = directory / "evidence.json"
            if evidence.is_file():
                record = read_json(evidence)
                classification = dict(record["classification"])
                if (record["attempt"]["id"] != attempt["id"] or classification.pop("classifierVersion") !=
                        CLASSIFIER_VERSION or record["artifacts"] != artifact_records(directory)):
                    raise InvalidSetup("pre-commit evidence differs from its sealed artifacts")
                self.state.finish(attempt, evidence, Classification(**classification))
                continue
            slot = dict(self.state.db.execute("SELECT * FROM schedule WHERE id=?", (attempt["slot"],)).fetchone())
            elapsed = max(0, last_artifact - datetime.fromisoformat(attempt["started"]).timestamp())
            self.finish(slot, attempt, directory, classify(interrupted=True), {"partial": True}, elapsed)

    def execute_slot(self, slot, *, search_remaining=None):
        if slot["skip"]:
            return None
        attempts = self.state.attempts(slot["id"])
        retry = replacement_allowed([attempt["attribution"] for attempt in attempts])
        if attempts and not retry:
            return self.state.outcome(attempts[-1])
        if search_remaining is not None:
            count, seconds = search_remaining
            if count <= 0 or seconds < PROBE_SECONDS:
                return self.state.outcome(attempts[-1]) if attempts else classify(invalid=("search_budget",)).record()
        # Complete input checks (and plan sealing) before granting a runtime ID.
        self.backend.prepare(slot)
        attempt = self.state.begin(slot, self.session, attempts[0]["id"] if retry else None)
        directory = self.attempt_path(attempt["id"])
        directory.mkdir(mode=0o700, parents=True)
        started = self.clock()
        detail = {}
        try:
            result, detail = self.backend.measure(
                slot, attempt, directory, max_seconds=search_remaining[1] if search_remaining else None,
            )
        except SearchDeadline:
            result = classify(invalid=("search_budget_exhausted",))
        except KeyboardInterrupt:
            result = classify(interrupted=True)
        except (RuntimeFailure, OSError, ValueError, KeyError) as error:
            # Record code metadata only. Exception text may expose private input.
            error_class = type(error).__name__
            location = None
            for frame, line in walk_tb(error.__traceback__):
                module = frame.f_globals.get("__name__")
                if isinstance(module, str) and (module == "wb" or module.startswith("wb.")):
                    location = f"{module}.{frame.f_code.co_qualname}:{line}"
            detail = {"exceptionLocation": location}
            result = classify(invalid=(error_class,))
            print(f"Attempt {attempt['id']} failed during setup or measurement ({error_class} at {location}).",
                  flush=True)
        self.backend.cleanup(attempt, directory)
        elapsed = self.clock() - started
        if search_remaining and "search_budget_exhausted" in result.reasons:
            elapsed = max(elapsed, search_remaining[1])
        self.finish(slot, attempt, directory, result, detail, elapsed)
        if result.attribution == INTERRUPTED:
            raise KeyboardInterrupt
        if result.attribution == INVALID and not retry:
            remaining = (count - 1, seconds - elapsed) if search_remaining is not None else None
            return self.execute_slot(slot, search_remaining=remaining)
        return result.record()

    def explore(self):
        sealed = self.state.milestone("confirmation")
        if sealed is not None:
            return
        ceilings = self.state.milestone("stock")
        ceiling = min(block["effective"] for block in ceilings)
        seal = {}
        for entry, allocation in self.manifest["searchOrder"]:
            seed = self.search_seed(entry, allocation, ceiling)
            probes, elapsed, total_attempts = self.search(entry, allocation, ceiling,
                choose_rate=partial(next_probe, seed_rate=seed["rate"]))
            seal[f"{entry}/{allocation}"] = {"rates": candidates(ceiling, probes), "wallSeconds": elapsed,
                                              "attempts": total_attempts, "probes": len(probes), "searchSeed": seed}
        self.state.seal("confirmation", seal, self.scored_slots(seal, ceilings))

    def search_seed(self, entry, allocation, ceiling):
        frozen = self.manifest.get("frozen", {}).get(f"{entry}/{allocation}", {})
        if "bestPassingTuningRate" not in frozen:
            return {"source": "protocol-default", "rate": min(500, ceiling)}
        return {"source": "frozen-tuning", "rate": min(frozen["bestPassingTuningRate"], ceiling),
                **{key: frozen[key] for key in ("bestPassingTuningRate", "sweepId", "sweepSha256", "selected")}}

    def search(self, entry, allocation, ceiling, *, kind="search", choose_rate=next_probe):
        probes = []
        elapsed = 0
        total_attempts = 0

        def consume(slot):
            nonlocal elapsed, total_attempts
            existing = self.state.attempts(slot["id"])
            prior = sum(read_json(self.attempt_path(row["id"]) / "evidence.json")["wallSeconds"] for row in existing)
            remaining = MAX_PROBES - total_attempts - len(existing), SEARCH_SECONDS - elapsed - prior
            result = self.execute_slot(slot, search_remaining=remaining)
            probes.append(Probe(slot["rate"], self.probe_outcome(result)))
            for row in self.state.attempts(slot["id"]):
                elapsed += read_json(self.attempt_path(row["id"]) / "evidence.json")["wallSeconds"]
                total_attempts += 1

        for slot in self.state.slots(kind):
            if (slot["entry"], slot["allocation"]) == (entry, allocation):
                consume(slot)
        while (rate := choose_rate(ceiling, probes, elapsed)) is not None and total_attempts < MAX_PROBES:
            with self.state.db:
                slot = self.state.schedule(kind, 0, entry, allocation, rate)
            consume(slot)
        return probes, elapsed, total_attempts

    @staticmethod
    def probe_outcome(result):
        return result["observed"] == "pass" if result["determinate"] else None

    def scored_slots(self, seal, ceilings):
        for block, ceiling in zip(self.manifest["blocks"], ceilings, strict=True):
            conditions = []
            for entry in block["entries"]:
                for allocation in self.manifest["allocations"]:
                    for rate in seal[f"{entry}/{allocation}"]["rates"]:
                        conditions.append(("confirmation", block["id"], entry, allocation, rate, None))
                    if not seal[f"{entry}/{allocation}"]["rates"]:
                        conditions.append(("confirmation", block["id"], entry, allocation, 0, "no-search-candidate"))
                if "baseline" in self.manifest["allocations"]:
                    rates = dict.fromkeys((100, 500, self.manifest["referenceHigh"]))
                    for rate in rates:
                        skip = "high-rate-unavailable" if not rate else (
                            "stock-limited" if rate > ceiling["stock"] else
                            "generator-limited" if rate > ceiling["generator"] else None)
                        conditions.append(("reference", block["id"], entry, "baseline", rate, skip))
            # Independently shuffle the conditions within each entry's seeded order.
            for entry in block["entries"]:
                yield from shuffled(int(block["seed"]), f"conditions/{entry}",
                                    (item for item in conditions if item[2] == entry))

    def seal_overload(self, confirmations):
        if self.state.milestone("overload") is not None:
            return
        evidence = {}
        for entry, allocation in self.manifest["searchOrder"]:
            key = f"{entry}/{allocation}"
            evidence[key] = confirmation(confirmations.get(key, {}))
        slots = []
        for block in self.manifest["blocks"]:
            for entry in shuffled(int(block["seed"]), "overload", block["entries"]):
                if "baseline" in self.manifest["allocations"]:
                    lower = evidence[f"{entry}/baseline"]["lower"]
                    slots.append(("overload", block["id"], entry, "baseline", lower or 0,
                                  None if lower else "no-confirmed-sustainable-throughput"))
        self.state.seal("overload", evidence, slots)

    def run(self):
        self.explore()
        confirmations = defaultdict(lambda: defaultdict(list))
        scored = sorted(self.state.slots("confirmation") + self.state.slots("reference"), key=lambda row: row["id"])
        for slot in scored:
            result = self.execute_slot(slot)
            if slot["pass"] == "confirmation" and slot["rate"]:
                outcomes = confirmations[f"{slot['entry']}/{slot['allocation']}"][slot["rate"]]
                if result:
                    outcomes.append(result)
        self.seal_overload(confirmations)
        for slot in self.state.slots("overload"):
            self.execute_slot(slot)
        if self.state.milestone("complete") is None:
            self.state.seal("complete", {"finishedAt": utc_now()})
