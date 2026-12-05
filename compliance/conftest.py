from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import subprocess

import pytest

from compliance.http import Api, ComplianceFailure, Contract, require
from compliance.job_fixtures import notification_work, workers
from compliance.postgres import FixtureControl, Observer
from wb import schema
from wb.contract import COVERAGE, contract_digest, contract_version
from wb.dataset.storage import read_manifest
from wb.postgresql import PostgreSQL, PostgreSQLObserverUnavailable
from wb.runtime.entry import Entry, read_json, write_json
from wb.runtime.lifecycle import Lifecycle
from wb.runtime.services import digest_file

ROOT = Path(__file__).resolve().parents[1]
# Each marked test records the coverage map categories it exercises.
CASE = "wb_case"
# Each hosted runner gets its own restore and workers. Put the two longest
# three-kill cases on different runners, and spread out the two near-limit holds.
SMOKE_FAULT_CASES = {
    "core": (
        "jobs.fault.file-deletion-retry",
        "jobs.report.s3-success-before-publication.hard-kill",
        "jobs.report.s3-success-before-publication.timeout",
    ),
    "recovery": (
        "jobs.fault.notification-commit-before-ack",
        "jobs.report.healthy-near-attempt-limit",
        "jobs.fault.three-killed-starts-and-shutdown",
    ),
    "attempt-limits": (
        "jobs.fault.healthy-and-timed-out-attempt",
        "jobs.report.three-killed-starts",
    ),
}


def pytest_addoption(parser):
    group = parser.getgroup("Web Benchmark compliance")
    group.addoption("--wb-state-dir", type=Path, default=os.environ.get(
        "WB_STATE_DIR", Path.home() / ".local/state/web-benchmark",
    ))
    group.addoption(
        "--wb-diagnostic", action="store_true", help="Permit a selected subset of cases and label evidence diagnostic",
    )
    group.addoption("--wb-evidence", type=Path, required=True, help="Path for redacted JSON evidence")
    group.addoption(
        "--wb-smoke-shard", choices=tuple(SMOKE_FAULT_CASES),
        help="Run one partition of the full hosted CI smoke suite on a fresh attempt",
    )
    group.addoption(
        "--wb-scope", type=Path, default=None,
        help="Build-phase only: file listing implemented operation IDs, one per line. Cases that "
        "exercise none of them are skipped and recorded as out of scope. Qualifying runs never use a scope.",
    )


def read_scope(path):
    if path is None:
        return None
    lines = (line.split("#", 1)[0].strip() for line in path.read_text(encoding="utf-8").splitlines())
    return {line for line in lines if line}


def pytest_configure(config):
    config.addinivalue_line("markers", "wb_queue_fault: queue leases, timeout and shutdown boundary cases")
    config.addinivalue_line("markers", "wb_case(id, *coverage): stable ID and (operation, category) entries")
    config.wb_collection_failed = False


def pytest_collection_modifyitems(config, items):
    contract = Contract(ROOT)
    scope = read_scope(config.getoption("--wb-scope"))
    shard = config.getoption("--wb-smoke-shard")
    if scope is not None and (unknown := sorted(scope - contract.coverage.keys())):
        raise pytest.UsageError(f"Unknown operations in --wb-scope: {', '.join(unknown)}")
    covered = set()
    case_ids = set()
    for item in items:
        mark = item.get_closest_marker(CASE)
        if mark is None:
            raise pytest.UsageError(f"{item.nodeid} needs a stable wb_case ID")
        case_id, *coverage = mark.args
        if hasattr(item, "callspec"):
            case_id = f"{case_id}.{item.callspec.id}"
        if case_id in case_ids:
            raise pytest.UsageError(f"Duplicate compliance case ID {case_id}")
        case_ids.add(case_id)
        for operation, category in coverage:
            if not contract.coverage.get(operation, {}).get(category):
                raise pytest.UsageError(f"{case_id} has an unknown or empty coverage map category")
            covered.add((operation, category))
        item.wb_evidence = {
            "id": case_id, "coverage": [
                {"operation": operation, "category": category} for operation, category in coverage
            ],
            "http": [], "witnesses": {}, "phases": {},
        }
        if scope is not None and coverage and not {operation for operation, _ in coverage} <= scope:
            item.wb_evidence["outOfScope"] = True
            item.add_marker(pytest.mark.skip(reason="operation not in the build-phase scope"))

    operations = set(contract.operations)
    if scope is not None:
        operations &= scope
    required = {
        (operation, category)
        for operation in operations
        for category, claims in contract.coverage[operation].items() if claims
    }
    missing = sorted(required - covered)
    if shard is not None:
        select_smoke_shard(config, items, shard)
    config.wb_evidence = {
        "cases": [item.wb_evidence for item in items], "missingCategories": missing,
        "diagnostic": config.getoption("--wb-diagnostic"),
        "scope": sorted(scope) if scope is not None else None,
    }
    if shard is not None:
        config.wb_evidence["smokeShard"] = shard


def select_smoke_shard(config, items, shard):
    assignments = {case_id: name for name, cases in SMOKE_FAULT_CASES.items() for case_id in cases}
    collected_faults = {item.wb_evidence["id"] for item in items if item.get_closest_marker("wb_queue_fault")}
    if len(assignments) != sum(map(len, SMOKE_FAULT_CASES.values())) or assignments.keys() != collected_faults:
        raise pytest.UsageError("Every wb_queue_fault case must be assigned to exactly one smoke shard")
    selected, deselected = [], []
    for item in items:
        if assignments.get(item.wb_evidence["id"], "core") == shard:
            selected.append(item)
        else:
            deselected.append(item)
    # Run regular cases first and exhaustion last so a failed recovery cannot
    # leave a pending job for later cases in the same shard.
    fault_order = {case_id: position for position, case_id in enumerate(SMOKE_FAULT_CASES[shard], start=1)}
    selected.sort(key=lambda item: fault_order.get(item.wb_evidence["id"], 0))
    items[:] = selected
    config.hook.pytest_deselected(items=deselected)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    item.wb_evidence["phases"][report.when] = report.outcome
    item.wb_evidence.setdefault("phaseDurationSeconds", {})[report.when] = round(report.duration, 6)
    report.sections.clear()
    if getattr(report, "wasxfail", None) or item.get_closest_marker("xfail"):
        item.wb_evidence["xfail"] = True
    if report.failed and call.excinfo:
        error = call.excinfo.value
        diagnostic = type(error).__name__
        if isinstance(error, ComplianceFailure):
            diagnostic = str(error)
        if isinstance(error, PostgreSQLObserverUnavailable):
            diagnostic = "The PostgreSQL observer transport is unavailable"
            item.wb_evidence.setdefault("infrastructurePhases", []).append(report.when)
        item.wb_evidence.setdefault("diagnostics", {})[report.when] = diagnostic
        report.longrepr = f"{item.wb_evidence['id']} ({report.when}) {diagnostic}"
    if report.failed or report.when == "teardown":
        save_evidence(item.config, item.config.wb_evidence)
    return report


def pytest_exception_interact(node, call, report):
    if report.when == "collect":
        node.config.wb_collection_failed = True


def save_evidence(config, evidence):
    for destination in {
        config.getoption("--wb-evidence"), getattr(config, "wb_attempt_archive", None),
    } - {None}:
        destination.parent.mkdir(parents=True, exist_ok=True)
        write_json(destination, evidence)


def pytest_sessionfinish(session, exitstatus):
    evidence = getattr(session.config, "wb_evidence", {})
    evidence["collectionFailed"] = session.config.wb_collection_failed
    if evidence.get("diagnostic") is False and not session.config.option.collectonly and exitstatus == pytest.ExitCode.OK:
        successful = {"setup": "passed", "call": "passed", "teardown": "passed"}
        out_of_scope = {"setup": "skipped", "teardown": "passed"}
        if evidence["missingCategories"] or any(
            case.get("xfail") or case["phases"] != (out_of_scope if case.get("outOfScope") else successful)
            for case in evidence["cases"]
        ):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
    evidence["exitCode"] = int(session.exitstatus)
    save_evidence(session.config, evidence)


def pytest_terminal_summary(terminalreporter, config):
    evidence = getattr(config, "wb_evidence", {})
    for operation, category in evidence.get("missingCategories", []):
        terminalreporter.write_line(f"Missing compliance coverage for {operation} ({category})")


@dataclass(frozen=True)
class Attempt:
    runtime: Lifecycle
    entry: Entry
    active: dict
    dataset: dict
    database: PostgreSQL


@pytest.fixture(scope="session")
def contract():
    return Contract(ROOT)


@pytest.fixture(scope="session")
def attempt(pytestconfig, contract):
    runtime = Lifecycle(ROOT, Path(pytestconfig.getoption("--wb-state-dir")).resolve())
    require(runtime.active.is_file(), "Start an entry with a prepared Small snapshot before compliance")
    active = read_json(runtime.active)
    require(active["phase"] == "running" and Path(active["root"]) == ROOT, "Expected the running attempt from this checkout")
    entry = Entry(ROOT, ROOT / active["entry"], active["allocation"], runtime.state, runtime.pins)
    build = entry.built_images()
    active_snapshot = Path(active["snapshot"])
    dataset_path = active_snapshot / "dataset-manifest.json"
    require(dataset_path.is_file(), "Expected a verified dataset in the active snapshot")
    dataset = read_manifest(ROOT, dataset_path)
    require(dataset["scale"] == "small", "Compliance requires the Small dataset scale")
    snapshot, receipt = runtime.prepared(entry, build, "small", dataset["revision"])
    require(active_snapshot == snapshot, "Expected the active attempt to use the prepared snapshot")
    require(active.get("restore", {}).get("receiptSha256") == digest_file(snapshot / "receipt.json")
            and "deltaApplySeconds" in active["restore"], "Expected a verified canonical restore and bookkeeping delta")
    pin = {"version": contract_version(contract.spec), "sha256": contract_digest(ROOT)}
    require(pin == entry.data["contract"], "Entry manifest and compliance contract pins must agree")
    attempt_dir = runtime.directory(active)
    try:
        (attempt_dir / "compliance-used").touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        raise ComplianceFailure("Start a fresh restored attempt before running the compliance suite") from None
    pytestconfig.wb_attempt_archive = attempt_dir / "compliance-suite.json"
    pytestconfig.wb_evidence["inputs"] = {
        "entry": entry.id,
        "allocation": entry.allocation,
        "profile": "idiomatic-production",
        "attempt": active["id"],
        "ciWithoutSlice": active.get("ciWithoutSlice", False),
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, cwd=ROOT).strip(),
        "buildKey": build["key"],
        "images": {name: image["image"] for name, image in build["images"].items()},
        "nginxRevision": entry.data["images"]["nginx"]["configRevision"],
        "services": runtime.pins,
        "entryManifestSha256": digest_file(entry.path),
        "contract": pin,
        "coverageMapSha256": digest_file(ROOT / COVERAGE),
        "schema": {str(path.relative_to(ROOT)): digest_file(path) for path in schema.migration_paths(ROOT)},
        "suite": {
            str(path.relative_to(ROOT)): sha256(path.read_bytes()).hexdigest()
            for path in sorted((ROOT / "compliance").rglob("*.py"))
        },
        "pythonLockSha256": digest_file(ROOT / "platform/uv.lock"),
        "dependencyLocks": {
            path: digest_file(ROOT / path) for path in entry.data["build"]["dependencyLocks"]
        },
        "placement": read_json(runtime.directory(active) / "cgroups-before-warmup.json"),
        "small": {
            "revision": dataset["revision"], "manifestSha256": receipt["dataset"]["manifestSha256"],
            "snapshot": receipt["snapshotId"],
        },
        "resources": entry.resources,
        "queue": entry.data["queue"],
        "workerProcesses": entry.workers,
        "sourceRecordSha256": digest_file(entry.repo_path(entry.data["sourceRecord"])),
        "tuning": entry.data["tuning"]["idiomatic-production"][entry.allocation],
    }
    database = runtime.service_runtime(active).database()
    database.verify_image(ROOT)
    require(not schema.check_schema(ROOT, database, entry.data, "wb_entry"), "Schema drift before compliance")
    pytestconfig.wb_evidence["schemaCheckBefore"] = "passed"
    yield Attempt(runtime, entry, active, dataset, database)
    require(not schema.check_schema(ROOT, database, entry.data, "wb_entry"), "Schema drift after compliance")
    pytestconfig.wb_evidence["schemaCheckAfter"] = "passed"


@pytest.fixture
def evidence(request):
    return request.node.wb_evidence


@pytest.fixture
def api(attempt, contract, evidence):
    return Api(contract, evidence)


@pytest.fixture
def observer(attempt):
    return Observer(attempt.database)


@pytest.fixture
def control(attempt):
    return FixtureControl(attempt.database)


@pytest.fixture
def organisations(attempt):
    return attempt.dataset["organisations"]


@pytest.fixture
def administrator(organisations):
    return organisations[0]["roleLogins"]["Administrator"]
