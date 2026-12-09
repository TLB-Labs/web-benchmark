from time import monotonic, sleep
from uuid import uuid4

import pytest

from compliance.concurrency import blocked_transactions, transaction_gate, witnessed_race
from compliance.directory_fixtures import Founder, create_role, found, member_path, role_path, roles
from compliance.http import require
from compliance.job_fixtures import until
from compliance.report_fixtures import (
    CRITERIA, CSV_HEADER, csv_witness, download_report, get_report, key_header, ready_report, report_notifications,
    report_path, report_row, request_report, seed_closed_work, terminal_notification, verify_request_activity,
)
from compliance.test_tracer import case, problem, sign_in
from compliance.test_work_lifecycle import member_as
from compliance.work_fixtures import hierarchy, reject

GOLDEN = CSV_HEADER + (
    "'+Café,\"'-Plant, east\",2,\"'=Confirm \"\"wiring\"\"\",2025-03-09,\"'\rline1\rline2\nx\",1"
    ",'\tMária,30,45,61,91,GBP\r\n"
    "'+Café,\"'-Plant, east\",2,\"'=Confirm \"\"wiring\"\"\",2025-03-09,A space stays unquoted,1,"
    "'\tMária,30,0,61,0,GBP\r\n"
    "'+Café,\"'-Plant, east\",2,\"'=Confirm \"\"wiring\"\"\",2025-03-09,Position two,2,"
    "'\tMária,30,30,61,61,GBP\r\n"
    "'+Café,\"'-Plant, east\",10,'@Finish,2025-03-09,Last,1,'\tMária,30,30,61,61,GBP\r\n"
).encode("utf-8")


@case("reports.csv.golden-and-empty", ("downloadReport", "positive"), ("createReport", "positive"))
def test_report_csv_golden_and_empty(api, control, observer, workers, evidence):
    admin = found(api, control)
    seeded_roles = roles(api, admin)
    requester = member_as(api, control, admin, seeded_roles["Viewer"])
    assignee = member_as(api, control, admin, seeded_roles["Technician"])
    customer, project = hierarchy(api, admin, budget="10000")
    seed_closed_work(control, admin, assignee, project, customer)
    _, empty_project = hierarchy(api, admin)

    workers.idle()
    workers.stop()
    try:
        report, reply = request_report(api, requester, CRITERIA | {"projectId": project["id"]})
        empty, _ = request_report(api, requester, CRITERIA | {"projectId": empty_project["id"]})
        require(report["timeZone"] == "America/New_York", "The report captures the organisation time zone")
        require(reply.header("Location") == f"/organisations/{admin.path['organisationId']}/reports/{report['id']}",
                "Acceptance includes the report's canonical polling URI")
        require(get_report(api, requester, report) == report and report["state"] == "queued",
                "The queued representation is immediately durable and pollable")
        verify_request_activity(observer, requester, report)
        reject(api, "downloadReport", requester, report_path(requester, report), "report_not_ready")
        control.execute("UPDATE organisations SET time_zone = 'UTC' WHERE id = :'org'",
                        org=admin.path["organisationId"])
    finally:
        workers.replace()

    ready = ready_report(api, requester, report, monotonic() + 30)
    require(ready["timeZone"] == "America/New_York", "Generation uses the captured time zone")
    data = download_report(api, requester, ready)
    require(data == GOLDEN, "The archived closed-work report differs from its golden CSV bytes")
    ready_report(api, requester, empty, monotonic() + 30)
    empty_data = download_report(api, requester, empty)
    require(empty_data == CSV_HEADER, "An empty project report contains exactly the header and CRLF")
    verify_request_activity(observer, requester, report)
    terminal_notification(observer, requester, report, report_row(observer, requester, report), "report_ready")
    evidence["witnesses"].update(golden=csv_witness(data), empty=csv_witness(empty_data))


@case("reports.csv.snapshot-past-keepalive", ("createReport", "positive"), ("downloadReport", "positive"))
def test_report_snapshot_survives_keepalive(api, attempt, control, observer, workers, evidence):
    requester = found(api, control)
    workers.idle()
    with transaction_gate(attempt.database, "LOCK TABLE tasks IN ACCESS EXCLUSIVE MODE;", idle_timeout=20) as gate:
        report, _ = request_report(api, requester)
        until(lambda: blocked_transactions(observer, gate), monotonic() + 8,
              "Expected the report snapshot to wait on the tasks table")
        held_at = monotonic()
        sleep(6)

    held_for = monotonic() - held_at
    ready = ready_report(api, requester, report, monotonic() + 30)
    row = report_row(observer, requester, ready)
    require(row["attempt_number"] == 1, "The report must publish on the first attempt after the snapshot hold")
    require(download_report(api, requester, ready) == CSV_HEADER, "The empty report contains the CSV header")
    evidence["witnesses"].update(snapshotHoldSeconds=round(held_for, 3), publishedAttempt=1)


@pytest.mark.parametrize("same", [True, False], ids=["same-criteria", "changed-criteria"])
@case("reports.create.concurrent-replay", ("createReport", "positive"))
def test_report_replay_races(api, attempt, control, observer, evidence, same):
    admin = found(api, control)
    requester = member_as(api, control, admin, roles(api, admin)["Manager"])
    key = str(uuid4())
    alternative = CRITERIA | ({"projectId": None} if same else {"toDate": "2025-03-10"})

    def contender(criteria):
        return lambda: request_report(api, requester, criteria, key=key, expected=(200, 202, 409))

    replies = witnessed_race(
        [contender(CRITERIA), contender(alternative)],
        gate=transaction_gate(attempt.database, "LOCK TABLE reports IN SHARE MODE;"),
        observe=lambda gate: blocked_transactions(observer, gate),
        evidence=evidence,
    )
    (created, accepted), (other, later) = sorted(replies, key=lambda pair: pair[1].status != 202)
    require(accepted.status == 202 and later.status == (200 if same else 409),
            "Concurrent use of a key returned the wrong acceptance and replay or conflict statuses")
    if same:
        require(created["id"] == other["id"] and accepted.header("Location") == later.header("Location"),
                "Both successful contenders identify the same report")
    else:
        problem(other, "idempotency_key_conflict")

    rows = observer.rows("""
        SELECT id::text FROM reports
        WHERE organisation_id = :'org' AND requester_membership_id = :'member'
    """, org=admin.path["organisationId"], member=requester.membership_id)
    require(rows == [{"id": created["id"]}], "Concurrent commands committed exactly one report")
    verify_request_activity(observer, requester, created)
    ready = ready_report(api, requester, created, monotonic() + 30)
    control.execute("UPDATE organisations SET time_zone = 'UTC' WHERE id = :'org'", org=admin.path["organisationId"])
    replay, replayed = request_report(
        api, requester, {field: ready[field] for field in ("fromDate", "toDate", "projectId")}, key=key, expected=200,
    )
    require(replay == ready and replayed.header("Location") == accepted.header("Location"),
            "A later replay returns the current representation and the original Location and time zone")
    terminal_notification(observer, requester, created, report_row(observer, requester, created), "report_ready")
    evidence["witnesses"].update(reportId=created["id"], committedReports=1, requestActivityRecords=1)


def field_error(body, kind, location, pointer, code):
    problem(body, kind)
    require([(error["location"], error["pointer"], error["code"]) for error in body["errors"]]
            == [(location, pointer, code)], "The problem identifies the invalid report field")


@case("reports.validation", ("createReport", "validation"), ("listReports", "validation"),
      ("getReport", "validation"), ("downloadReport", "validation"))
def test_report_validation(api, control, workers):
    admin = found(api, control)
    requester = member_as(api, control, admin, roles(api, admin)["Viewer"])
    key = str(uuid4())
    for headers, code in [
        ({}, "required"), (key_header(key.upper()), "invalid_format"),
        (key_header(key + ", " + key), "duplicate"), (key_header(""), "invalid_format"),
    ]:
        invalid, _ = api.operation("createReport", 400, token=requester.token, path=requester.path,
                                   payload=CRITERIA, extra_headers=headers)
        field_error(invalid, "invalid_parameters", "header", "Idempotency-Key", code)

    for payload, error in [
        ({"fromDate": "2024-01-01", "toDate": "2025-01-01"}, ("/toDate", "out_of_range")),
        (CRITERIA | {"toDate": "2025-03-08"}, ("/toDate", "invalid_combination")),
        (CRITERIA | {"fromDate": "2025-02-29"}, ("/fromDate", "invalid_format")),
        (CRITERIA | {"projectId": 1}, ("/projectId", "invalid_type")),
        ({"toDate": "2025-03-09"}, ("/fromDate", "required")),
    ]:
        invalid, _ = request_report(api, requester, payload, key=key, expected=422)
        field_error(invalid, "validation_failed", "body", *error)

    for query, field, code in [("state=complete", "state", "invalid_value"),
                               ("offset=2147483648", "offset", "out_of_range"),
                               ("limit=0", "limit", "out_of_range")]:
        invalid, _ = api.operation("listReports", 400, token=requester.token, path=requester.path, query=query)
        field_error(invalid, "invalid_parameters", "query", field, code)

    for operation in ("getReport", "downloadReport"):
        invalid, _ = api.operation(operation, 400, token=requester.token, path=requester.path | {"reportId": "01"})
        field_error(invalid, "invalid_parameters", "path", "reportId", "invalid_format")

    workers.idle()
    workers.stop()
    try:
        report, _ = request_report(api, requester, {"fromDate": "2024-01-01", "toDate": "2024-12-31"}, key=key)
        reject(api, "downloadReport", requester, report_path(requester, report), "report_not_ready")
        conflict, _ = request_report(api, requester, key=key, expected=409)
        problem(conflict, "idempotency_key_conflict")
    finally:
        workers.replace()


@case("reports.generation.current-eligibility-and-visibility", ("getReport", "positive"),
      ("getReport", "isolation"), ("downloadReport", "isolation"))
def test_report_generation_rechecks_eligibility(api, control, observer, evidence, workers):
    admin = found(api, control)
    org = admin.path["organisationId"]
    role = create_role(api, admin, "Reporting", ["see_all_work", "see_reports"])
    limited = member_as(api, control, admin, role)
    denied_role = create_role(api, admin, "Reporting during request", ["see_all_work", "see_reports"])
    denied = member_as(api, control, admin, denied_role)
    technician = member_as(api, control, admin, roles(api, admin)["Technician"])
    suspended = member_as(api, control, admin, roles(api, admin)["Viewer"])
    customer, project = hierarchy(api, admin, budget="10000")
    seed_closed_work(control, admin, technician, project, customer)
    control.execute("UPDATE work_orders SET owner_membership_id = :'limited' WHERE organisation_id = :'org' AND number = 10",
                    org=org, limited=limited.membership_id)
    baseline = workers.idle()
    workers.stop()
    try:
        partial, _ = request_report(api, limited)
        # This second requester loses all access to the formerly visible project.
        only_reports = create_role(api, admin, "Reports without global visibility", ["see_all_work", "see_reports"])
        without_project = member_as(api, control, admin, only_reports)
        invisible, _ = request_report(api, without_project, CRITERIA | {"projectId": project["id"]})
        forbidden, _ = request_report(api, denied)
        inactive, _ = request_report(api, suspended)
        for changed_role, permissions in [(role, ["see_reports"]), (only_reports, ["see_reports"]), (denied_role, [])]:
            api.operation("updateRole", 200, token=admin.token, path=role_path(admin, changed_role),
                          payload={"version": changed_role["version"], "permissions": permissions})
        api.operation("updateMembership", 200, token=admin.token,
                      path=member_path(admin, {"id": suspended.membership_id}),
                      payload={"version": 1, "state": "suspended"})
    finally:
        workers.replace()
    for requester, report, expected in [
        (limited, partial, CSV_HEADER + GOLDEN.split(b"\r\n")[-2] + b"\r\n"),
        (without_project, invisible, CSV_HEADER),
    ]:
        ready = ready_report(api, requester, report, monotonic() + 30)
        require(download_report(api, requester, ready) == expected, "CSV uses work visibility at generation")

    require(workers.idle(30) == baseline, "Ineligibility has no retries or terminal queue failure")
    for requester, report in [(denied, forbidden), (suspended, inactive)]:
        reject(api, "getReport", requester, report_path(requester, report), "not_found", status=404)
        reject(api, "downloadReport", requester, report_path(requester, report), "not_found", status=404)
        row = report_row(observer, requester, report)
        require(row["state"] == "failed" and row["failure_code"] == "requester_ineligible"
                and row["attempt_number"] == 1 and row["object_key"] is None and row["finished_at"] is not None,
                "Lost permission or an inactive membership fails once without an object")
    terminal_notification(observer, denied, forbidden, report_row(observer, denied, forbidden), "report_failed")
    require(report_notifications(observer, suspended, inactive) == [],
            "An inactive requester receives no terminal notification")
    evidence["witnesses"].update(failedOnFirstAttempt=2, invisibleProjectBytes=len(CSV_HEADER))


@case("journey.viewers-reporting-round", ("getDashboard", "positive"), ("createReport", "positive"),
      ("getReport", "positive"), ("downloadReport", "positive"), ("listNotifications", "positive"))
def test_viewers_reporting_round(api, organisations, observer, workers, evidence):
    org = organisations[0]
    login = org["roleLogins"]["Viewer"]
    session = sign_in(api, login)
    token = session["accessToken"]
    path = {"organisationId": org["organisationId"]}
    memberships, _ = api.operation("listMyMemberships", 200, token=token)
    selected = [m for m in memberships["items"] if m["organisation"]["id"] == org["organisationId"]]
    require(len(selected) == 1 and selected[0]["role"]["name"] == "Viewer",
            "The Viewer can select the organisation from their memberships")
    viewer = Founder(path, login["userId"], selected[0]["id"], login["email"], token)
    api.operation("getDashboard", 200, token=token, path=path)
    # Designated Small report for the first organisation, spanning a year of seeded closed work.
    criteria = {"fromDate": "2025-01-01", "toDate": "2025-12-31"}
    key = str(uuid4())
    workers.idle(30)
    started = monotonic()
    report, accepted = request_report(api, viewer, criteria, key=key)
    replay, replayed = request_report(api, viewer, criteria, key=key, expected=200)
    require(replay["id"] == report["id"] and accepted.header("Location") == replayed.header("Location"),
            "The Viewer replays the same report request")
    ready = ready_report(api, viewer, report, started + 30)
    ready_at = monotonic()
    data = download_report(api, viewer, ready)
    require(data.startswith(CSV_HEADER) and len(data) > len(CSV_HEADER),
            "The designated Small report contains closed work")
    page, _ = api.operation("listNotifications", 200, token=token, path=path, query="read=false")
    expected = {"type": "report_ready", "record": {"type": "report", "id": report["id"]},
                "workOrderNumber": None, "workOrderTitle": None, "taskTitle": None}
    require(any(item["actor"] == {"type": "worker"} and item["events"] == [expected]
                and item["occurredAt"] == ready["finishedAt"] for item in page["items"]),
            "The Viewer receives the terminal notification at the report's finished time")
    verify_request_activity(observer, viewer, report)
    evidence["witnesses"].update(reportId=report["id"], readyElapsedMs=round((ready_at - started) * 1000, 3),
                                 csv=csv_witness(data))
