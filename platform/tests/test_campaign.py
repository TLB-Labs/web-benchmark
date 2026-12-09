from contextlib import nullcontext
from dataclasses import dataclass
import json
from pathlib import Path
from threading import Barrier, Event
import tomllib
from types import SimpleNamespace
from uuid import uuid4

import pytest

from wb.benchmark.catalog import Organisation
from wb.benchmark.reconcile import Evidence, Reconciliation
from wb.benchmark.schedule import Phase
from wb.benchmark.tokens import read_block
from wb.campaign import backend as live
from wb.campaign import telemetry
from wb.campaign.executor import Executor
from wb.campaign.measurement import NS, Foreground, queue_evidence, recovery_time
from wb.campaign.protocol import (
    CLASSIFIER_VERSION, VERSION, Probe, block_seed, candidates, classify, confirmation, next_probe,
)
from wb.campaign.state import campaign_lock, open_state
from wb.runtime import services
from wb.runtime.entry import read_json
from wb.runtime.host import InvalidSetup, RuntimeFailure
from wb.runtime.lifecycle import transition_lock
from wb.runtime.services import digest_file

ENTRY = "framework/runtime"


def test_session_preflight_names_the_missing_pinned_k6_image(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    image = tomllib.loads((root / "platform/k6/lock.toml").read_text())["goImage"]
    state = SimpleNamespace(directory=tmp_path, manifest={
        "commit": "test", "entries": {}, "dataset": {}, "bundle": str(tmp_path),
        "calibration": {"path": str(tmp_path / "calibration.json")},
    })
    backend = live.LiveBackend(state, SimpleNamespace(root=root), None, "session")

    def docker(*args, **kwargs):
        assert args[:2] == ("image", "inspect") and args[-1] == image
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(live, "committed_checkout", lambda _: "test")
    monkeypatch.setattr(services, "docker", docker)

    with pytest.raises(InvalidSetup) as error:
        backend.session_preflight()
    assert image in str(error.value)


def test_deletion_probe_covers_backlog_and_last_due_slot(tmp_path, monkeypatch):
    anchor = 1000 * NS
    now = anchor + 20 * NS
    targets = [{"ordinal": i, "effect": {"delete": True, "objectKey": str(i)}} for i in range(0, 10000, 200)]
    targets.extend([
        {"ordinal": 9998, "effect": {"delete": True, "objectKey": "failed"}},
        {"ordinal": 9999, "effect": {"delete": True, "objectKey": "last"}},
    ])
    monkeypatch.setattr(telemetry, "slots", lambda *_, **__: iter(targets))
    monkeypatch.setattr(telemetry, "Trace", lambda *_: SimpleNamespace(anchor=anchor))
    monkeypatch.setattr(telemetry.time, "time_ns", lambda: now)
    paired = Barrier(2, timeout=1)

    def status(method, path, *, timeout):
        assert method == "HEAD" and timeout < 1
        key = path.rsplit("/", 1)[-1]
        if key in ("0", "200") and now == anchor + 20 * NS:
            paired.wait()
        return {"last": 404, "failed": 503}.get(key, 200)

    phase = {"id": "hold", "rate": "500"}
    store = SimpleNamespace(bucket="test", status=status)
    probe = telemetry.DeletionProbe(tmp_path, {"phases": [phase]}, tmp_path, store)
    with probe.pool:
        assert probe.sample()["absent"] == [{
            "phase": "hold", "ordinal": 9999, "observedUnixNS": now, "dueUnixNS": now - 2_000_000,
        }]
        assert len(probe.present) == len(targets) - 2
        assert ("hold", 9998) not in probe.present


def test_deletion_observer_takes_final_sample_when_drain_settles(tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry, "collector_affinity", nullcontext)
    sampled = Event()

    def sample():
        sampled.set()
        return {"absent": []}

    path = tmp_path / "deletions.jsonl"
    with telemetry.Observer(path, sample, 60) as observer:
        assert sampled.wait(1)
        observer.sample_on_stop = True

    assert path.read_text().splitlines() == ['{"absent":[]}', '{"absent":[]}']


@pytest.mark.parametrize("last_present", [None, 115 * NS])
@pytest.mark.parametrize("object_present", [True, False])
def test_unfinished_deletion_is_a_queue_outcome_if_polled(last_present, object_present):
    due = 100 * NS
    identity = "hold", 0
    slot = {
        "ordinal": 0, "organisationId": "1", "actor": {"membershipId": "2"}, "status": 204,
        "effect": {"kind": "attachment", "id": "3", "delete": True, "objectKey": "file", "action": "deleted"},
    }
    rows = [{"kind": "activity", "organisationId": "1", "actorId": "2", "recordKind": "attachment",
             "recordId": "3", "action": "deleted"}]
    store = SimpleNamespace(list_keys=lambda: ["file"] if object_present else [])
    events = []
    recon = Reconciliation(Evidence(rows, store), deletion_times={}, observe=events.append,
                           deletion_present={identity: last_present} if last_present is not None else {})
    recon.inspect("hold", due, slot, SimpleNamespace(correct=True, status=204, problem=0, id=0, due=0))
    result = recon.finish()
    assert bool(result["errors"]["deletion_object_unverified"]) == object_present
    missing = bool(result["errors"]["deletion_latency_unobserved"])
    assert missing == (last_present is None)
    queue = queue_evidence([], {}, result, drained=True)
    invalid = ["missing_deletion_telemetry"] if missing else []
    assert classify(foreground=True, queue=queue["passed"], invalid=invalid).attribution == (
        "invalid" if missing else "entry-failure"
    )
    if last_present is not None:
        assert result["jobLatencies"] == {"fileDeletion": {"count": 1, "p95NS": None}}
        assert events[-1] == {"kind": "job-unfinished", "phase": "hold", "slot": 0,
                              "job": "fileDeletion", "latencyLowerBoundNS": 15 * NS}


def test_laravel_go_queue_observer_recognises_the_registered_report_job(monkeypatch):
    entry = SimpleNamespace(data={"queue": {
        "names": ["default"], "backend": "Laravel Go v0.1.1 PostgreSQL database queue",
    }})
    counters = {"queued": 1, "running": 0, "scheduled_retries": 0, "terminal_failures": 0}
    monkeypatch.setattr(telemetry, "query", lambda *_: json.dumps({"kind": "reports.generate", **counters}))

    assert telemetry.inspect_queue(None, entry, None, None)["report"] == counters


def test_live_block_bearers_cover_active_users_across_plans(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    manifest = bundle / "manifest.json"
    manifest.write_text("{}")
    dataset = {"scale": "small", "revision": 2, "manifestSha256": digest_file(manifest)}
    state = SimpleNamespace(directory=tmp_path, manifest={
        "entries": {}, "dataset": dataset, "bundle": str(bundle), "calibration": {"path": "calibration.json"},
    })
    runtime = SimpleNamespace(root=tmp_path, active=tmp_path / "active.json", prepare=lambda *_, **__: None)
    backend = live.LiveBackend(state, runtime, None, "session")
    organisation = Organisation({"id": 1, "zone": "UTC"}, "local")
    organisation.records["roles"][1] = {"name": "Viewer"}
    for membership, user, status in [(1, 11, "active"), (2, 12, "active"), (3, None, "invited"), (4, 13, "suspended")]:
        organisation.records["memberships"][membership] = {"user": user, "state": status, "role": 1}
    organisation.index()
    backend.catalog = SimpleNamespace(orgs={1: organisation})
    backend.host_fingerprint = {}
    backend.reserve = 0
    builds = []

    def verify_build():
        build = {}
        builds.append(build)
        return build

    entry = SimpleNamespace(id=ENTRY, allocation="baseline", built_images=verify_build)
    monkeypatch.setattr(backend, "program", lambda slot: (72, {}, [Phase("hold", slot["rate"], 30)]))
    monkeypatch.setattr(backend, "attempt_entry", lambda _: entry)
    monkeypatch.setattr(backend, "validate_entry", lambda *_: None)

    def seal_plan(root, path, seed, dataset, program, catalog, *, compress):
        assert compress
        user = "11" if program[0].tenths == 100 else "12"
        return {"users": [user]}

    monkeypatch.setattr(live, "seal_capacity", seal_plan)
    monkeypatch.setattr(live, "fingerprint", dict)
    monkeypatch.setattr(live, "check_ports", lambda: None)
    monkeypatch.setattr(live, "transition_lock", lambda **_: nullcontext())

    backend.prepare({"rate": 100})
    token_path = tmp_path / "private/72.json"
    original = token_path.read_bytes()
    _, tokens = read_block(token_path)
    assert set(tokens) == {"11", "12"}
    backend.prepare({"rate": 200})
    assert token_path.read_bytes() == original
    assert len(builds) == 2 and backend.prepared[1] is builds[-1]


def test_search_doubles_halves_and_bisects_with_budget():
    assert next_probe(2000, [], 0) == 500
    assert next_probe(310, [], 0) == 310
    assert next_probe(2000, [Probe(500, False)], 100) == 250
    assert next_probe(2000, [Probe(10, False)], 100) is None
    assert next_probe(2000, [Probe(500, True)], 100) == 1000
    bracket = [Probe(500, True), Probe(1000, False)]
    assert next_probe(2000, bracket, 170) == 750
    assert next_probe(2000, [Probe(500, True), Probe(525, False)], 170) is None
    assert next_probe(11, [Probe(10, True), Probe(11, False)], 170) is None
    assert next_probe(2000, [Probe(500, None)], 0) is None
    assert next_probe(2000, bracket, 871) is None
    assert next_probe(2000, bracket * 6, 0) is None
    assert next_probe(500, [Probe(500, True)], 30) == 250
    assert candidates(500, [Probe(500, True), Probe(250, True)]) == (250, 500)
    assert candidates(2000, bracket) == (500, 1000)
    assert candidates(2000, [Probe(500, False), Probe(250, False)]) == (250,)
    assert candidates(2000, [Probe(500, True), Probe(1000, None)]) == (500, 1000)


@pytest.mark.parametrize(("signals", "classification", "observed", "determinate", "upper", "medians"), [
    ({}, "pass", "pass", True, False, True),
    ({"invalid": ["swap_activity"]}, "invalid", "incomplete", False, False, False),
    ({"interrupted": True}, "interrupted", "incomplete", False, False, False),
    ({"ceiling": "stock-limited"}, "stock-limited", "pass", True, False, True),
    ({"ceiling": "generator-limited"}, "generator-limited", "pass", True, False, True),
    ({"generator": ["dispatch_lateness"]}, "generator-limited", "pass", False, False, False),
    ({"foreground": False, "supporting": ["database-limited"]}, "database-limited", "fail", False, False, False),
    ({"queue": False, "supporting": ["redis-limited"]}, "redis-limited", "fail", False, False, False),
    ({"queue": False, "supporting": ["storage-limited"]}, "storage-limited", "fail", False, False, False),
    ({"queue": False, "supporting": ["storage-limited", "redis-limited"]}, "unresolved", "fail", False, False, False),
    ({"foreground": False}, "entry-failure", "fail", True, True, False),
    ({"drops": True}, "unresolved", "fail", False, False, False),
    ({"drops": True, "independent_entry_failure": True}, "entry-failure", "fail", True, True, False),
    ({"drops": True, "independent_entry_failure": True, "generator": ["cpu"]},
     "generator-limited", "fail", False, False, False),
])
def test_classification_keeps_bounds_and_medians_independent(signals, classification, observed, determinate, upper,
                                                             medians):
    result = classify(**({"foreground": True, "queue": True} | signals))
    assert (result.attribution, result.observed, result.determinate, result.upper_bound, result.foreground_medians) == (
        classification, observed, determinate, upper, medians,
    )
    assert result.record()["classifierVersion"] == CLASSIFIER_VERSION


def test_confirmation_needs_five_determinate_outcomes():
    passed, failed = classify(foreground=True, queue=True).record(), classify().record()
    limited = classify(supporting=("database-limited",)).record()
    result = confirmation({500: [passed] * 3 + [failed] * 2, 600: [failed] * 5, 700: [passed] * 4 + [limited]})
    assert (result["lower"], result["upper"], result["width"]) == (500, 600, 100)
    assert result["rates"][700] == {"passes": 4, "determinate": 4, "status": "incomplete"}


def test_queue_gates_include_warmup_effects_drain_and_overload_recovery():
    start = 100 * NS
    metrics = {
        "overload_base": {"utcAnchorUnixNS": start, "durationSeconds": 60, "jobArrivals": {"report": 60},
                          "pooled": {"passed": True}},
        "overload_recovery": {"utcAnchorUnixNS": start + 120 * NS, "durationSeconds": 180,
                              "jobArrivals": {"report": 60}, "minutes": [{"passed": False}, {"passed": True}]},
    }
    samples = [{"unixNS": start + offset * NS,
                "kinds": {"report": {"queued": depth, "scheduled_retries": 0, "terminal_failures": 0}}}
               for offset, depth in ((10, 1), (140, 9), (210, 1), (280, 0))]
    effects = {"jobLatencies": {"fileDeletion": {"p95NS": 10 * NS}, "report": {"p95NS": 60 * NS}}, "errors": {}}
    queue = queue_evidence(samples, metrics, effects, True)
    assert queue["passed"]
    assert recovery_time(metrics, samples, queue) == 120
    assert not queue_evidence(samples, metrics, effects, False)["passed"]
    assert not queue_evidence(samples, metrics,
                              effects | {"errors": {"missing_notification_event": 1}}, True)["passed"]
    effects["jobLatencies"]["fileDeletion"]["p95NS"] += 1
    assert not queue_evidence(samples, metrics, effects, True)["passed"]


@pytest.mark.parametrize("pending, completes, drained", [
    (0, 1, True),
    (1, 2, True),
    (1, 121, False),
    (0, 121, False),
])
def test_drain_uses_a_fresh_empty_inspection_before_the_deadline(monkeypatch, pending, completes, drained):
    clock = 101 * NS
    start = 100 * NS
    calls = []

    def row(queued, at, end):
        return {"unixNS": at, "finishedUnixNS": end, "kinds": {"report": {"queued": queued}}}

    periodic = SimpleNamespace(failed=False, rows=[row(0, start, clock)])

    def sample(*, timeout):
        calls.append(timeout)
        return row(pending, clock, start + min(completes, 121) * NS if not pending else clock)

    def wait(seconds):
        nonlocal clock
        clock += round(seconds * NS)
        if clock >= start + completes * NS:
            periodic.rows.append(row(0, clock, clock))

    monkeypatch.setattr(telemetry.time, "time_ns", lambda: clock)
    monkeypatch.setattr(telemetry.time, "sleep", wait)
    fresh, final = telemetry.drain_queue(start, sample, periodic)
    assert len(calls) == 1 and fresh["kinds"]["report"]["queued"] == pending
    assert (final is not None) is drained
    if not pending and drained:
        assert final is fresh and clock == 101 * NS


@dataclass
class SyntheticClock:
    now: int = 0

    def __call__(self):
        return self.now


class SyntheticResponder:
    def __init__(self, state, clock, *, interrupt=None, invalid=False):
        self.state = state
        self.clock = clock
        self.interrupt = interrupt
        self.invalid = invalid
        self.cleaned = []
        self.executed = []

    def prepare(self, slot):
        pass

    def measure(self, slot, attempt, directory, *, max_seconds=None):
        # A distinct SQLite reader must see the attempt before startup.
        with open_state(self.state.directory) as restarted:
            assert restarted.unfinished() == [attempt]
        self.executed.append((slot["pass"], slot["id"], attempt["id"]))
        (directory / "arrival.partial").write_text("retained")
        self.clock.now += 90
        if slot["pass"] == self.interrupt:
            raise KeyboardInterrupt
        if self.invalid and slot["pass"] == "reference":
            return classify(invalid=("synthetic_host_activity",)), {}
        if slot["pass"] in ("search", "confirmation"):
            return classify(foreground=slot["rate"] <= 600, queue=True), {}
        return classify(foreground=True, queue=True, overload=slot["pass"] == "overload"), {}

    def cleanup(self, attempt, directory):
        self.cleaned.append(attempt["id"])


@pytest.fixture
def campaign(tmp_path):
    path = tmp_path / "campaign"
    manifest = {
        "id": "campaign", "seed": "72", "searchOrder": [[ENTRY, "baseline"]], "allocations": ["baseline"],
        "protocolVersion": VERSION, "classifierVersion": CLASSIFIER_VERSION, "referenceHigh": 100,
        "blocks": [{"id": block, "seed": str(block_seed(72, block)), "entries": [ENTRY]} for block in range(1, 6)],
    }
    with open_state(path, manifest=manifest) as state:
        state.seal("stock", [{"effective": 1000, "stock": 1100, "generator": 1000}] * 5)
    return path


def test_official_search_probes_the_frozen_seed_and_records_its_source(campaign):
    clock = SyntheticClock()
    with open_state(campaign) as state:
        frozen = {"bestPassingTuningRate": 1200, "sweepId": "a" * 24, "sweepSha256": "b" * 64, "selected": 1}
        state.manifest["frozen"] = {f"{ENTRY}/baseline": frozen}
        Executor(state, SyntheticResponder(state, clock), "session", clock=clock).explore()
        first = state.slots("search")[0]
        assert first["rate"] == 1000
        assert len(state.slots("search")) > 1
        attempt, = state.attempts(first["id"])
        evidence = json.loads((campaign / "attempts" / attempt["id"] / "evidence.json").read_text())
        assert evidence["searchSeed"] == frozen | {"source": "frozen-tuning", "rate": 1000}
        assert state.milestone("confirmation")[f"{ENTRY}/baseline"]["searchSeed"] == evidence["searchSeed"]
        assert {slot["block"] for slot in state.slots("confirmation")} == {1, 2, 3, 4, 5}


def test_interrupt_resume_preserves_evidence_and_sealed_schedule(campaign):
    clock = SyntheticClock()
    with open_state(campaign) as state:
        backend = SyntheticResponder(state, clock, interrupt="confirmation")
        executor = Executor(state, backend, "first", clock=clock)
        with pytest.raises(KeyboardInterrupt):
            executor.run()
        saved = state.milestone("confirmation")
        _, slot, original = backend.executed[-1]
        assert state.attempts(slot)[0]["attribution"] == "interrupted"
        assert state.milestone("overload") is None

    with open_state(campaign) as state:
        backend = SyntheticResponder(state, clock)
        executor = Executor(state, backend, "second", clock=clock)
        executor.recover()
        executor.run()
        assert state.milestone("confirmation") == saved
        assert state.milestone("overload")[f"{ENTRY}/baseline"]["lower"] <= 600
        assert state.milestone("complete")
        assert len(state.slots("overload")) == 5
        assert len(state.slots("reference")) == 10  # coincident high and 10/s share evidence
        original_attempt, replacement = state.attempts(slot)
        assert replacement["replaces"] == original_attempt["id"] == original
        assert all(kind != "search" for kind, _, _ in backend.executed)
        overloads = [index for index, (kind, _, _) in enumerate(backend.executed) if kind == "overload"]
        assert len(overloads) == 5 and overloads == list(range(overloads[0], len(backend.executed)))
        evidence = read_json(campaign / "attempts" / original / "evidence.json")
        assert evidence["artifacts"]["arrival.partial"]["bytes"] == len("retained")
        before = backend.executed[:]
        executor.run()
        assert backend.executed == before


def test_hard_interrupt_and_one_replacement(campaign):
    with open_state(campaign) as state:
        with state.db:
            slot = state.schedule("reference", 1, ENTRY, "baseline", 100)
        original = state.begin(slot, "first")
        output = campaign / "attempts" / original["id"]
        output.mkdir(parents=True)
        (output / "arrival.partial").write_text("interrupted")
    with open_state(campaign) as state:
        clock = SyntheticClock()
        backend = SyntheticResponder(state, clock, invalid=True)
        executor = Executor(state, backend, "second", clock=clock)
        executor.recover()
        assert backend.cleaned == [original["id"]]
        assert executor.execute_slot(slot)["attribution"] == "invalid"
        assert executor.execute_slot(slot)["attribution"] == "invalid"
        assert len(backend.executed) == 1
        assert len(state.attempts(slot["id"])) == 2
        assert (output / "arrival.partial").read_text() == "interrupted"


def test_measurement_exception_records_safe_location(campaign, tmp_path, monkeypatch, capsys):
    malformed = tmp_path / "malformed.json"
    malformed.write_text("private input")
    with open_state(campaign) as state:
        with state.db:
            slot = state.schedule("reference", 1, ENTRY, "baseline", 100)
        backend = SyntheticResponder(state, SyntheticClock())
        monkeypatch.setattr(backend, "measure", lambda *_, **__: read_json(malformed))
        executor = Executor(state, backend, "session", clock=backend.clock)

        assert executor.execute_slot(slot)["reasons"] == ("JSONDecodeError",)

        attempts = state.attempts(slot["id"])
        assert len(attempts) == 2
        lines = []
        for attempt in attempts:
            evidence = (executor.attempt_path(attempt["id"]) / "evidence.json").read_text()
            record = json.loads(evidence)
            assert record["classification"]["reasons"] == ["JSONDecodeError"]
            location = record["exceptionLocation"]
            function, line = location.rsplit(":", 1)
            assert function == "wb.runtime.entry.read_json" and line.isdecimal()
            assert "private input" not in evidence and "Expecting value" not in evidence
            lines.append(f"Attempt {attempt['id']} failed during setup or measurement (JSONDecodeError at {location}).")
        assert capsys.readouterr().out.splitlines() == lines


def test_campaign_lock_is_host_wide_and_independent_of_runtime_transition(monkeypatch):
    monkeypatch.setattr("wb.campaign.state.CAMPAIGN_SOCKET", "\0wb-test-" + uuid4().hex)
    monkeypatch.setattr("wb.runtime.lifecycle.TRANSITION_SOCKET", "\0wb-test-" + uuid4().hex)
    with campaign_lock():
        with pytest.raises(RuntimeFailure, match="campaign"):
            with campaign_lock():
                pytest.fail("second campaign lock acquired")
        with transition_lock():
            pass


def test_foreground_counts_late_and_missing_slots_at_scheduled_due_time():
    data = Foreground()
    for _ in range(19):
        data.add(SimpleNamespace(correct=True, outcome=3, observed=1, status=200, receive=2 * NS, due=NS))
    data.add(SimpleNamespace(correct=False, outcome=2, observed=0, status=0, receive=0, due=NS))
    result = data.record()
    assert result["p95NS"] == NS
    assert result["p99NS"] is None and result["p99Infinite"]
    assert result["drops"] == 1 and not result["passed"]


def test_recovers_final_evidence_written_before_sqlite_commit(campaign, monkeypatch):
    with open_state(campaign) as state:
        with state.db:
            slot = state.schedule("reference", 1, ENTRY, "baseline", 100)
        backend = SyntheticResponder(state, SyntheticClock())
        executor = Executor(state, backend, "first", clock=backend.clock)

        def power_loss(*args):
            raise KeyboardInterrupt

        monkeypatch.setattr(state, "finish", power_loss)
        with pytest.raises(KeyboardInterrupt):
            executor.execute_slot(slot)
        [original] = state.unfinished()
        assert (executor.attempt_path(original["id"]) / "evidence.json").is_file()

    with open_state(campaign) as state:
        backend = SyntheticResponder(state, SyntheticClock())
        executor = Executor(state, backend, "second", clock=backend.clock)
        executor.recover()
        assert not state.unfinished()
        assert executor.execute_slot(slot)["observed"] == "pass"
        assert backend.executed == []
