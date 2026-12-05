"""Run existing compliance cases against five test-only faults on a disposable attempt."""

from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest


# These are both pytest nodes and the stable case IDs expected in redacted evidence.
CASES = {
    "memberships.self-page": (
        "test_tracer.py::test_self_memberships_pagination", "wrong-total",
        "Pagination reports the user's full total and requested bounds",
    ),
    "organisation.switching": (
        "test_organisation_switching.py::test_organisation_switching", "leaked-organisation-marker",
        "Switch to the addressed organisation's own settings",
    ),
    "organisation.access": (
        "test_tracer.py::test_organisation_access_and_precedence", "altered-problem",
        "Expected the invalid_parameters problem",
    ),
    "jobs.notifications.read-and-delivery": (
        "test_notifications.py::test_notification_delivery_and_reads", "duplicated-job-effect",
        "Each assignment published one independent batch",
    ),
    "reports.csv.golden-and-empty": (
        "test_reports.py::test_report_csv_golden_and_empty", "corrupted-csv",
        "The archived closed-work report differs from its golden CSV bytes",
    ),
}

DUPLICATE_EFFECT = """
    WITH original AS (
        SELECT * FROM notifications WHERE organisation_id = :'org'::bigint ORDER BY id LIMIT 1
    ), duplicate AS (
        INSERT INTO notifications (organisation_id, command_id, recipient_membership_id,
            actor_type, actor_membership_id, event_at, read_at, created_at, updated_at)
        SELECT organisation_id, :'command'::uuid, recipient_membership_id,
            actor_type, actor_membership_id, event_at, read_at, created_at, updated_at
        FROM original
        RETURNING id
    )
    INSERT INTO notification_events (organisation_id, notification_id, position, event, record_type,
        record_id, work_order_number, work_order_title, task_title, created_at, updated_at)
    SELECT e.organisation_id, d.id, e.position, e.event, e.record_type,
        e.record_id, e.work_order_number, e.work_order_title, e.task_title, e.created_at, e.updated_at
    FROM original o JOIN notification_events e ON e.notification_id = o.id CROSS JOIN duplicate d;
"""


def change_reply(reply, body):
    headers = tuple((name, value) for name, value in reply.headers if name.lower() != "content-length")
    return replace(reply, body=body, headers=(*headers, ("Content-Length", str(len(body)))))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    case = item.wb_evidence
    _, mutant, _ = CASES[case["id"]]
    api = item.funcargs["api"]
    request = api.request
    markers = []

    def mutated_request(operation, *args, **kwargs):
        reply = request(operation, *args, **kwargs)
        if mutant == "wrong-total" and operation == "listMyMemberships" and reply.status == 200:
            value = json.loads(reply.body)
            value["total"] += 1
        elif mutant == "leaked-organisation-marker" and reply.status == 200:
            if operation == "updateOrganisation":
                markers.append(json.loads(reply.body)["name"])
                return reply
            if operation != "getOrganisation" or len(markers) != 2:
                return reply
            value = json.loads(reply.body)
            if value["name"] != markers[0]:
                return reply
            value["name"] = markers[1]
        elif mutant == "altered-problem" and operation == "getOrganisation" and reply.status == 400:
            value = {
                "type": "https://tlb-labs.github.io/web-benchmark/problems/malformed_request",
                "title": "Malformed request", "status": 400, "detail": "The request syntax or encoding is invalid.",
            }
        elif mutant == "corrupted-csv" and operation == "downloadReport" and reply.status == 200:
            case["witnesses"]["mutantApplied"] = mutant
            return change_reply(reply, reply.body.replace(b"GBP", b"USD", 1))
        else:
            return reply
        case["witnesses"]["mutantApplied"] = mutant
        return change_reply(reply, json.dumps(value).encode())

    with pytest.MonkeyPatch.context() as patch:
        if mutant == "duplicated-job-effect":
            observer = item.funcargs["observer"]
            control = item.funcargs["control"]
            rows = observer.rows

            def duplicate_effect(statement, **bindings):
                # Replay one delivery into the disposable database immediately before the
                # case counts committed batches. The normal read-only witness still runs.
                if "FROM notifications n JOIN notification_events e" in statement:
                    control.execute(DUPLICATE_EFFECT, org=bindings["org"], command=str(uuid4()))
                    case["witnesses"]["mutantApplied"] = mutant
                return rows(statement, **bindings)

            patch.setattr(observer, "rows", duplicate_effect)
        else:
            patch.setattr(api, "request", mutated_request)
        yield


def verify_mutants(baseline, mutated):
    if baseline["exitCode"] != 0 or mutated["exitCode"] != 1 or mutated["diagnostic"] is not True:
        raise ValueError("expected a successful baseline and a normal test failure in diagnostic mode")
    clean = {case["id"]: case for case in baseline["cases"]}
    faults = {case["id"]: case for case in mutated["cases"]}
    if faults.keys() != CASES.keys():
        raise ValueError("mutant run did not select exactly the five expected cases")
    for case_id, (_, mutant, diagnostic) in CASES.items():
        if clean.get(case_id, {}).get("phases") != {"setup": "passed", "call": "passed", "teardown": "passed"}:
            raise ValueError(f"{case_id} did not pass without the mutant")
        case = faults[case_id]
        if (
            case["phases"] != {"setup": "passed", "call": "failed", "teardown": "passed"}
            or case.get("diagnostics") != {"call": diagnostic}
            or case["witnesses"].get("mutantApplied") != mutant
        ):
            raise ValueError(f"{mutant} did not fail the intended assertion: {case.get('diagnostics', {})}")
        print(f"{mutant}: rejected by {case_id}")


def run_cases(evidence, *, mutated=False):
    # Load the fault plugin only in this subprocess. The suite and entry files are unchanged.
    root = Path(__file__).resolve().parents[2]
    plugin = ["-p", "compliance_mutants"] if mutated else []
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent)} if mutated else None
    return subprocess.run([
        sys.executable, "-m", "pytest", *plugin, "-q", "--wb-diagnostic",
        "--wb-evidence", str(evidence), *(f"compliance/{node}" for node, _, _ in CASES.values()),
    ], cwd=root, env=env).returncode


if __name__ == "__main__":
    first, second = sys.argv[1:]
    evidence = Path(second).resolve()
    if first == "--baseline-only":
        raise SystemExit(run_cases(evidence))
    if run_cases(evidence, mutated=True) != 1:
        raise SystemExit("the mutant run must exit with ordinary test failures")
    verify_mutants(json.loads(Path(first).read_bytes()), json.loads(evidence.read_bytes()))
