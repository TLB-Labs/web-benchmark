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
from wb.postgresql import PostgreSQL
from wb.runtime.entry import Entry, read_json, write_json
from wb.runtime.lifecycle import Lifecycle
from wb.runtime.services import digest_file

ROOT = Path(__file__).resolve().parents[1]
TRACER_OPERATIONS = {
    "register", "createSession", "deleteSession", "getMe", "listMyMemberships",
    "getOrganisation", "updateOrganisation",
    "listCustomers", "createCustomer", "getCustomer", "updateCustomer",
    "listProjects", "createProject", "getProject", "updateProject",
}
DIRECTORY_OPERATIONS = {
    "listMemberships", "createMembership", "updateMembership",
    "listRoles", "createRole", "updateRole", "deleteRole",
}
WORK_LIFECYCLE_OPERATIONS = {
    "listWorkOrders", "createWorkOrder", "getWorkOrder", "updateWorkOrder", "transitionWorkOrder",
    "listTasks", "createTask", "getTask", "updateTask", "deleteTask", "transitionTask",
}
CONTRIBUTION_OPERATIONS = {
    "listComments", "createComment", "updateComment", "deleteComment",
    "listAttachments", "createAttachment", "downloadAttachment", "deleteAttachment",
    "listActivityRecords", "getDashboard",
}
NOTIFICATION_OPERATIONS = {"listNotifications", "markAllNotificationsRead", "markNotificationRead"}
REPORT_OPERATIONS = {"listReports", "createReport", "getReport", "downloadReport"}
# Each marked test records the coverage map categories it exercises.
CASE = "wb_case"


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
    config.addinivalue_line("markers", "wb_queue_fault: real-time worker recovery and shutdown cases")
    config.addinivalue_line("markers", "wb_queue_fault: queue leases, timeout and shutdown boundary cases")
    config.addinivalue_line("markers", "wb_case(id, *coverage): stable ID and (operation, category) entries")


def pytest_collection_modifyitems(config, items):
    contract = Contract(ROOT)
    scope = read_scope(config.getoption("--wb-scope"))
    if scope is not None and (unknown := sorted(scope - contract.coverage.keys())):
        raise pytest.UsageError(f"Unknown operations in --wb-scope: {', '.join(unknown)}")
    covered = set()
    records = {}
    for item in items:
        mark = item.get_closest_marker(CASE)
        if mark is None:
            raise pytest.UsageError(f"{item.nodeid} needs a stable wb_case ID")
        case_id, *coverage = mark.args
        if hasattr(item, "callspec"):
            case_id = f"{case_id}.{item.callspec.id}"
        if case_id in records:
            raise pytest.UsageError(f"Duplicate compliance case ID {case_id}")
        for operation, category in coverage:
            if not contract.coverage.get(operation, {}).get(category):
                raise pytest.UsageError(f"{case_id} has an unknown or empty coverage map category")
            covered.add((operation, category))
        records[case_id] = {
            "id": case_id, "coverage": [
                {"operation": operation, "category": category} for operation, category in coverage
            ],
            "http": [], "witnesses": {}, "phases": {},
        }
        if scope is not None and coverage and not {operation for operation, _ in coverage} <= scope:
            records[case_id]["outOfScope"] = True
            item.add_marker(pytest.mark.skip(reason="operation not in the build-phase scope"))
        item.wb_evidence = records[case_id]

    operations = (
        TRACER_OPERATIONS | DIRECTORY_OPERATIONS | WORK_LIFECYCLE_OPERATIONS
        | CONTRIBUTION_OPERATIONS | NOTIFICATION_OPERATIONS | REPORT_OPERATIONS
    )
    if scope is not None:
        operations &= scope
    required = {
        (operation, category)
        for operation in operations
        for category, claims in contract.coverage[operation].items() if claims
    }
    missing = sorted(required - covered)
    config.wb_evidence = {
        "cases": list(records.values()), "missingCategories": missing,
        "diagnostic": config.getoption("--wb-diagnostic"),
        "scope": sorted(scope) if scope is not None else None,
    }


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    item.wb_evidence["phases"][report.when] = report.outcome
    report.sections.clear()
    if report.failed and call.excinfo:
        error = call.excinfo.value
        diagnostic = str(error) if isinstance(error, ComplianceFailure) else type(error).__name__
        item.wb_evidence.setdefault("diagnostics", {})[report.when] = diagnostic
        report.longrepr = f"{item.wb_evidence['id']} ({report.when}) {diagnostic}"
    return report


def pytest_sessionfinish(session, exitstatus):
    evidence = getattr(session.config, "wb_evidence", None)
    if evidence is None:
        return
    if not evidence["diagnostic"] and not session.config.option.collectonly and exitstatus == pytest.ExitCode.OK:
        successful = {"setup": "passed", "call": "passed", "teardown": "passed"}
        out_of_scope = {"setup": "skipped", "teardown": "passed"}
        if evidence["missingCategories"] or any(
            case["phases"] != (out_of_scope if case.get("outOfScope") else successful)
            for case in evidence["cases"]
        ):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
    evidence["exitCode"] = int(session.exitstatus)
    destination = session.config.getoption("--wb-evidence")
    destination.parent.mkdir(parents=True, exist_ok=True)
    write_json(destination, evidence)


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
    pin = {"version": contract_version(contract.spec), "sha256": contract_digest(ROOT)}
    require(pin == entry.data["contract"], "Entry manifest and compliance contract pins must agree")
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
