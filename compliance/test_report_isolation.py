from dataclasses import replace
from pathlib import Path
from time import monotonic
from uuid import uuid4

import pytest

from compliance.directory_fixtures import add_member, create_role, found, member_path, role_path, roles
from compliance.http import Api, Contract, require
from compliance.isolation import ABSENT_ID, Invocation, check_isolation, isolation_cases
from compliance.postgres import FixtureControl
from compliance.report_fixtures import CRITERIA, REPORT_OPERATIONS, key_header, ready_report, report_path, request_report
from compliance.test_tracer import case
from compliance.test_work_lifecycle import member_as
from compliance.work_fixtures import hierarchy


def pytest_generate_tests(metafunc):
    if "report_isolation_case" in metafunc.fixturenames:
        contract = Contract(Path(__file__).resolve().parents[1])
        metafunc.parametrize("report_isolation_case", list(isolation_cases(contract, REPORT_OPERATIONS)))


@pytest.fixture(scope="module")
def report_isolation(attempt, contract):
    api = Api(contract, {"http": []})
    control = FixtureControl(attempt.database)
    admin, foreign, invited = (found(api, control) for _ in range(3))
    starting = roles(api, admin)
    requester, other, suspended = (member_as(api, control, admin, starting["Viewer"]) for _ in range(3))
    limited = member_as(api, control, admin, create_role(api, admin, "Requester with limited work", ["see_reports"]))
    role = create_role(api, admin, "Requester with temporary permission", ["see_reports"])
    revoked_requester = member_as(api, control, admin, role)
    foreign_membership = add_member(api, foreign, other.email, roles(api, foreign)["Viewer"])
    foreign_requester = replace(other, path=foreign.path, membership_id=foreign_membership["id"])
    api.operation("updateMembership", 200, token=admin.token, path=member_path(admin, {"id": suspended.membership_id}),
                  payload={"version": 1, "state": "suspended"})
    control.invitations(invited.email, [admin.path["organisationId"]])
    revoked_token = control.token(requester.user_id)
    api.operation("deleteSession", 204, token=revoked_token)
    _, project = hierarchy(api, admin)
    _, foreign_project = hierarchy(api, foreign)
    key = str(uuid4())

    primary, _ = request_report(api, requester, key=key)
    second, _ = request_report(api, requester)
    other_report, _ = request_report(api, other, key=key)
    foreign_report, _ = request_report(api, foreign_requester, key=key)
    old, _ = request_report(api, revoked_requester)
    for actor, report in [
        (requester, primary), (requester, second), (other, other_report),
        (foreign_requester, foreign_report), (revoked_requester, old),
    ]:
        ready_report(api, actor, report, monotonic() + 30)
    api.operation("updateRole", 200, token=admin.token, path=role_path(admin, role),
                  payload={"version": role["version"], "permissions": []})

    normal = Invocation(requester.token, requester.path)
    item = replace(normal, path=report_path(requester, primary))
    command = replace(normal, extra_headers=key_header(key), payload=CRITERIA | {"projectId": project["id"]})
    alternatives = {
        "createReport": {
            "absent_parent": replace(command, payload=CRITERIA | {"projectId": ABSENT_ID}),
            "foreign_body_reference": replace(command, payload=CRITERIA | {"projectId": foreign_project["id"]}),
            "invisible_record": replace(command, token=limited.token),
        },
        "getReport": {
            "other_requester": replace(item, token=other.token),
            "lost_permission": replace(item, token=revoked_requester.token, path=report_path(revoked_requester, old)),
        },
    }
    alternatives["downloadReport"] = alternatives["getReport"]
    actors = {
        "expired_bearer": control.token(requester.user_id, expired=True), "revoked_bearer": revoked_token,
        "missing_permission": revoked_requester.token, "invited": invited.token, "suspended": suspended.token,
    }
    invocations = {"listReports": normal, "createReport": command, "getReport": item, "downloadReport": item}
    foreign_ids = {"organisationId": foreign.path["organisationId"], "reportId": foreign_report["id"]}
    return invocations, actors, foreign_ids, alternatives, (second, primary, other_report, foreign_report)


def test_report_isolation(api, report_isolation, report_isolation_case):
    invocations, actors, foreign_ids, alternatives, _ = report_isolation
    operation = report_isolation_case.operation
    check_isolation(api, report_isolation_case, invocations[operation], actors=actors,
                    foreign_ids=foreign_ids, alternatives=alternatives.get(operation, {}))


@case("reports.list.requester-page-and-key-scope", ("listReports", "positive"),
      ("listReports", "isolation"), ("createReport", "isolation"))
def test_report_list(api, report_isolation):
    invocations, _, _, _, (latest, first, other, foreign) = report_isolation
    normal = invocations["listReports"]
    page, _ = api.operation("listReports", 200, **vars(normal))
    require((page["total"], page["offset"], page["limit"]) == (2, 0, 25)
            and [report["id"] for report in page["items"]] == [latest["id"], first["id"]],
            "Report rows and totals are requester-only and sort newest first")
    page, _ = api.operation("listReports", 200, **vars(replace(normal, query="state=ready&offset=1&limit=1")))
    require((page["total"], page["offset"], page["limit"]) == (2, 1, 1)
            and [report["id"] for report in page["items"]] == [first["id"]],
            "Ready report pagination retains the filtered requester total")
    page, _ = api.operation("listReports", 200, **vars(replace(normal, query="state=queued")))
    require(page["total"] == 0 and not page["items"], "Queued state excludes ready reports")
    require(len({report["id"] for report in (first, other, foreign)}) == 3,
            "One key is accepted independently for different requesters and organisations")
