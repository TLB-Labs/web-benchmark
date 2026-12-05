from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from wb.compliance import previous_attempt, reuse, valid_suite
from wb.compliance_inputs import digest, official_dataset
from wb.runtime import host
from wb.runtime.entry import read_json, write_json
from wb.runtime.host import InvalidSetup
from wb.runtime.lifecycle import transition_lock
from wb.runtime.worker_control import WorkerControl
from wb.runtime.services import digest_file

ROOT = Path(__file__).resolve().parents[2]
COMPLETE_CASE = {"id": "startup.readiness", "phases": dict.fromkeys(("setup", "call", "teardown"), "passed")}
PREVIOUS = "0" * 24
INCIDENT = "https://github.com/TLB-Labs/web-benchmark/issues/71"


@pytest.fixture
def job_fixtures(monkeypatch, pytestconfig):
    monkeypatch.syspath_prepend(str(ROOT))
    pytestconfig.addinivalue_line("markers", "wb_case: stable compliance case")
    from compliance import job_fixtures

    return job_fixtures


@pytest.mark.parametrize("read", ["inspect", "idle", "settle"])
def test_queue_reads_observe_state_after_one_docker_timeout(monkeypatch, job_fixtures, read):
    now, timeouts = 0, []
    monkeypatch.setattr(job_fixtures, "monotonic", lambda: now)
    counts = {"reports": {"queued": 0, "running": 0, "scheduled_retries": 0, "terminal_failures": 0}}

    def inspect(*, timeout):
        nonlocal now
        timeouts.append(timeout)
        if len(timeouts) == 1:
            now = 6
            raise host.CommandTimeout("docker")
        return counts

    witnesses = {}
    workers = job_fixtures.ObservedWorkers(SimpleNamespace(inspect_queue=inspect), witnesses)
    arguments = (lambda sample: sample == counts, 10, "Settlement failed") if read == "settle" else ()
    assert getattr(workers, read)(*arguments) == counts
    assert witnesses["queueInspectionTimeouts"] == 1
    # Each attempt gets the full 10 s unless the caller's deadline is closer.
    assert timeouts == ([10, 4] if read == "settle" else [10, 10])


def test_queue_does_not_retry_past_its_deadline(monkeypatch, job_fixtures):
    now, timeouts = 0, []
    monkeypatch.setattr(job_fixtures, "monotonic", lambda: now)

    def inspect(*, timeout):
        nonlocal now
        timeouts.append(timeout)
        now += timeout
        raise host.CommandTimeout("docker")

    workers = job_fixtures.ObservedWorkers(SimpleNamespace(inspect_queue=inspect), {})
    with pytest.raises(job_fixtures.ComplianceFailure, match="command timed out"):
        workers.idle(timeout=8)
    assert timeouts == [8]


def test_worker_diagnostics_redact_unsanitised_runtime_failures(job_fixtures):
    def inspect(*, timeout):
        raise host.RuntimeFailure("private settings and stderr")

    workers = job_fixtures.ObservedWorkers(SimpleNamespace(inspect_queue=inspect), {})
    with pytest.raises(job_fixtures.ComplianceFailure, match=r"^Worker queue inspection: RuntimeFailure$"):
        workers.inspect()


def test_worker_stop_names_lock_wait_in_redacted_diagnostics(monkeypatch, job_fixtures):
    monkeypatch.setattr("wb.runtime.lifecycle.TRANSITION_SOCKET", f"\0wb-compliance-test-{uuid4().hex}")
    monkeypatch.setattr("wb.runtime.worker_control.LOCK_WAIT", 0)
    group = object.__new__(WorkerControl)
    witnesses = {}
    workers = job_fixtures.ObservedWorkers(group, witnesses)
    with transition_lock():
        with pytest.raises(job_fixtures.ComplianceFailure, match=r"^Worker stop: host transition lock wait timed out$"):
            workers.stop()
    assert "startedAt" not in witnesses["workerEvents"][0]


def write_attempt(directory, attempt, record, suite):
    path = directory / "attempts" / attempt / "qualification.json"
    path.parent.mkdir(parents=True)
    suite_path = path.with_name("suite.json")
    write_json(suite_path, suite)
    write_json(path, {
        "attempt": attempt, "suiteSha256": digest_file(suite_path), "startedAt": "2026-12-03T00:00:00+00:00",
        **record,
    })
    return path


def test_only_a_complete_unscoped_suite_passes():
    configuration = {
        "entry": "implementation/entry", "profile": "idiomatic-production", "contract": {"version": "1.0.0"},
        "small": {"scale": "small", "revision": 2, "manifestSha256": "manifest"},
        "suite": {"compliance/test_example.py": "case", "contract/coverage.yaml": "coverage"},
    }
    active = {"id": PREVIOUS, "allocation": "baseline"}
    provenance = {"commit": "commit", "buildKey": "build", "snapshot": {"id": "snapshot"}}
    evidence = {
        "exitCode": 0, "diagnostic": False, "scope": None, "missingCategories": [],
        "schemaCheckBefore": "passed", "schemaCheckAfter": "passed", "cases": [COMPLETE_CASE],
        "inputs": {
            "entry": "implementation/entry", "profile": "idiomatic-production", "allocation": "baseline",
            "attempt": PREVIOUS, "ciWithoutSlice": False, "commit": "commit", "buildKey": "build",
            "contract": {"version": "1.0.0"},
            "small": {"revision": 2, "manifestSha256": "manifest", "snapshot": "snapshot"},
            "suite": {"compliance/test_example.py": "case"}, "coverageMapSha256": "coverage",
        },
    }
    assert valid_suite(evidence, 0, active, configuration, provenance)
    for changes in (
        {"diagnostic": True}, {"scope": []}, {"smokeShard": "core"},
        {"missingCategories": [["getMe", "positive"]]},
        {"schemaCheckAfter": None}, {"cases": []}, {"cases": [COMPLETE_CASE | {"xfail": True}]},
        {"cases": [COMPLETE_CASE | {"phases": {"setup": "passed", "call": "skipped", "teardown": "passed"}}]},
        {"inputs": evidence["inputs"] | {"attempt": "wrong"}}, {"exitCode": 1},
    ):
        assert not valid_suite(evidence | changes, 0, active, configuration, provenance)
    assert not valid_suite(evidence, 1, active, configuration, provenance)


def test_only_one_documented_infrastructure_retry(tmp_path):
    prior = write_attempt(tmp_path, PREVIOUS, {
        "verdict": "non-qualifying", "outcome": "infrastructure-failure",
    }, {"exitCode": 2, "cases": [{"id": "case", "phases": {"setup": "passed"}}]})
    assert previous_attempt(tmp_path, None, None)[0] == prior
    with pytest.raises(InvalidSetup, match="documented infrastructure failure"):
        previous_attempt(tmp_path, PREVIOUS, None)
    assert previous_attempt(tmp_path, PREVIOUS, INCIDENT)[0] == prior
    second = write_attempt(tmp_path, "1" * 24, {
        "verdict": "non-qualifying", "outcome": "infrastructure-failure",
    }, {"exitCode": 2})
    with pytest.raises(InvalidSetup, match="already used"):
        previous_attempt(tmp_path, "1" * 24, INCIDENT)
    assert [path for path in (prior, second) if path.is_file()] == [prior, second]


@pytest.mark.parametrize("suite", [
    {"cases": [{"id": "case", "phases": {"call": "failed"}}]},
    {"collectionFailed": True},
    {"exitCode": 0},
])
def test_interruption_does_not_erase_a_case_or_collection_failure(tmp_path, suite):
    write_attempt(tmp_path, PREVIOUS, {"verdict": "non-qualifying", "outcome": "incomplete"}, suite)
    with pytest.raises(InvalidSetup, match="no observed case failure"):
        previous_attempt(tmp_path, PREVIOUS, INCIDENT)


def test_unavailable_observer_can_be_retried_without_overriding_a_case_failure(tmp_path):
    observation = {"id": "observation", "phases": {"call": "failed"}, "infrastructurePhases": ["call"]}
    prior = write_attempt(tmp_path, PREVIOUS, {
        "verdict": "non-qualifying", "outcome": "infrastructure-failure",
    }, {"exitCode": 1, "cases": [observation]})
    assert previous_attempt(tmp_path, PREVIOUS, INCIDENT)[0] == prior
    write_json(prior.with_name("suite.json"), {"exitCode": 1, "cases": [
        observation, {"id": "another-case", "phases": {"call": "failed"}},
    ]})
    with pytest.raises(InvalidSetup, match="no observed case failure"):
        previous_attempt(tmp_path, PREVIOUS, INCIDENT)


def test_new_official_dataset_selection_cites_the_unchanged_small_pass(tmp_path):
    original = official_dataset(ROOT, "enterprise", 1)
    selected = official_dataset(ROOT, "enterprise", 2)
    configuration = {"reviewedInputSha256": "review", "small": {"manifestSha256": "small"}}
    provenance = {"commit": "commit"}
    source = write_attempt(tmp_path, PREVIOUS, {
        "formatVersion": 1, "configuration": configuration, "configurationSha256": digest(configuration),
        "verdict": "qualifying", "outcome": "passed", "officialDataset": original, "provenance": provenance,
    }, {"cases": [COMPLETE_CASE]})
    before = digest_file(source)
    assert reuse(tmp_path, source, read_json(source), configuration, provenance, selected) == 0
    receipt, = (tmp_path / "selections").glob("*.json")
    rebound = read_json(receipt)
    assert rebound["configurationSha256"] == digest(configuration)
    assert rebound["smallPass"]["qualificationSha256"] == before == digest_file(source)
    assert rebound["officialDataset"] == selected
    assert rebound["officialDatasetRequirements"] == ["verified-snapshot", "pilot-evidence"]

    changed = deepcopy(configuration)
    changed["small"]["manifestSha256"] = "changed-small"
    assert digest(changed) != rebound["configurationSha256"]
    with pytest.raises(InvalidSetup, match="does not match the frozen configuration"):
        reuse(tmp_path, source, read_json(source), changed, provenance, selected)
    write_json(source.with_name("suite.json"), {})
    with pytest.raises(InvalidSetup, match="checksum"):
        reuse(tmp_path, source, read_json(source), configuration, provenance, selected)
