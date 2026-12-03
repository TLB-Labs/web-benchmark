"""Shared business requests and committed witnesses for reports."""

from hashlib import sha256
from time import monotonic
from uuid import uuid4

from compliance.http import require
from compliance.job_fixtures import until

REPORT_OPERATIONS = ("listReports", "createReport", "getReport", "downloadReport")
CRITERIA = {"fromDate": "2025-03-09", "toDate": "2025-03-09"}
CSV_HEADER = (
    b"customer_name,project_name,work_order_number,work_order_title,work_order_closed_date,"
    b"task_title,task_position,assignee_name,estimated_minutes,actual_minutes,"
    b"estimated_value_minor,actual_value_minor,currency\r\n"
)


def key_header(key):
    return {"Idempotency-Key": key}


def request_report(api, requester, criteria=CRITERIA, *, key=None, expected=202):
    return api.operation("createReport", expected, token=requester.token, path=requester.path,
                         payload=criteria, extra_headers=key_header(key if key is not None else str(uuid4())))


def report_path(requester, report):
    return requester.path | {"reportId": report["id"]}


def get_report(api, requester, report):
    return api.operation("getReport", 200, token=requester.token, path=report_path(requester, report))[0]


def ready_report(api, requester, report, deadline):
    def ready():
        result = get_report(api, requester, report)
        require(result["state"] != "failed", "Report generation failed before it could be downloaded")
        return result if result["state"] == "ready" else None

    return until(ready, deadline, "Expected the report to become ready before the deadline", interval=0.25)


def download_report(api, requester, report):
    data, reply = api.operation("downloadReport", 200, token=requester.token, path=report_path(requester, report))
    require(reply.header("Content-Disposition") == f'attachment; filename="report-{report["id"]}.csv"',
            "The report attachment filename identifies the published report")
    require(reply.header("Content-Type").lower() == "text/csv; charset=utf-8",
            "The report declares UTF-8 CSV")
    return data


def report_row(observer, requester, report):
    row, = observer.rows("""
        SELECT state, attempt_number, object_key, failure_code, finished_at::text
        FROM reports WHERE organisation_id = :'org' AND id = :'id'
    """, org=requester.path["organisationId"], id=report["id"])
    return row


def report_notifications(observer, requester, report):
    return observer.rows("""
        SELECT n.actor_type, n.actor_membership_id::text, n.recipient_membership_id::text,
               n.event_at::text, e.event, e.position, e.record_type, e.record_id::text
        FROM notifications n LEFT JOIN notification_events e
          ON n.organisation_id = e.organisation_id AND n.id = e.notification_id
        WHERE n.organisation_id = :'org' AND n.report_id = :'id' ORDER BY n.id, e.position
    """, org=requester.path["organisationId"], id=report["id"])


def terminal_notification(observer, requester, report, row, kind):
    require(report_notifications(observer, requester, report) == [{
        "actor_type": "worker", "actor_membership_id": None,
        "recipient_membership_id": requester.membership_id, "event_at": row["finished_at"],
        "event": kind, "position": 1, "record_type": "report", "record_id": report["id"],
    }], "The terminal state has exactly one corresponding worker notification")


def request_activity(observer, requester, report):
    return observer.rows("""
        SELECT action, actor_membership_id::text, before_values, after_values
        FROM activity_records
        WHERE organisation_id = :'org' AND record_type = 'report' AND record_id = :'id'
    """, org=requester.path["organisationId"], id=report["id"])


def verify_request_activity(observer, requester, report):
    require(request_activity(observer, requester, report) == [{
        "action": "requested", "actor_membership_id": requester.membership_id, "before_values": None,
        "after_values": {k: report[k] for k in ("requesterId", "fromDate", "toDate", "projectId", "timeZone", "state")},
    }], "Exactly one request activity record preserves the criteria and queued state")


def seed_closed_work(control, admin, assignee, project, customer):
    """Exercise DST, archived work, sorting ties and text bytes from canonical rows."""
    org = admin.path["organisationId"]
    control.execute(r"""
        BEGIN;
        UPDATE organisations SET time_zone = 'America/New_York' WHERE id = :'org';
        UPDATE users SET name = E'\tMária' WHERE id = :'assignee_user';
        UPDATE customers SET state = 'archived', name = '+Café' WHERE id = :'customer';
        UPDATE projects SET state = 'archived', name = '-Plant, east' WHERE id = :'project';
        INSERT INTO work_orders (organisation_id, project_id, owner_membership_id, number, title, state,
                                 approved_at, closed_at)
        SELECT :'org', :'project', :'owner', number,
               CASE number WHEN 2 THEN '=Confirm "wiring"' WHEN 10 THEN '@Finish' ELSE 'Outside' END,
               'closed', '2025-01-01T12:00Z', CASE number
                   WHEN 2 THEN '2025-03-09T05:00:00Z'::timestamptz
                   WHEN 9 THEN '2025-03-10T04:00:00Z'::timestamptz
                   WHEN 10 THEN '2025-03-10T03:59:59.999999Z'::timestamptz
                   ELSE '2025-03-09T04:59:59.999999Z'::timestamptz
               END
        FROM generate_series(1,10) AS number;
        UPDATE work_order_counters SET last_number = 10 WHERE organisation_id = :'org';
        INSERT INTO tasks (id, organisation_id, work_order_id, assignee_membership_id, position,
                           title, state, estimated_minutes, actual_minutes, hourly_rate_minor)
        SELECT COALESCE(special_id + :'org'::bigint, nextval(pg_get_serial_sequence('tasks', 'id'))),
               :'org', wo.id, :'assignee', task.position, task.title, task.state, 30, task.actual, 121
        FROM work_orders wo JOIN (VALUES
            (1, 1, 'Just before', 'done', 45, NULL::bigint),
            (2, 1, E'\rline1\rline2\nx', 'done', 45, 80000000000000000),
            (2, 1, 'A space stays unquoted', 'done', 0, 9000000000000000),
            (2, 2, 'Position two', 'done', 30, NULL),
            (2, 3, 'Cancelled', 'cancelled', NULL, NULL),
            (9, 1, 'Just after', 'done', 45, NULL),
            (10, 1, 'Last', 'done', 30, NULL)
        ) AS task(number, position, title, state, actual, special_id) ON task.number = wo.number
        WHERE wo.organisation_id = :'org';
        COMMIT;
    """, org=org, project=project["id"], customer=customer["id"], owner=admin.membership_id,
        assignee=assignee.membership_id, assignee_user=assignee.user_id)


def csv_witness(data, started=None):
    result = {"bytes": len(data), "sha256": sha256(data).hexdigest()}
    if started is not None:
        result["elapsedMs"] = round((monotonic() - started) * 1000, 3)
    return result
