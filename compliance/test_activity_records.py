from dataclasses import replace

from compliance.contribution_fixtures import create_comment, upload_attachment
from compliance.directory_fixtures import add_member, create_role, found, role_path
from compliance.http import require
from compliance.isolation import ABSENT_ID
from compliance.test_tracer import case
from compliance.work_fixtures import create_order, create_task, hierarchy, reject, task_path


def activity(api, actor, record_type, record_id):
    return api.operation("listActivityRecords", 200, token=actor.token, path=actor.path,
                         query=f"recordType={record_type}&recordId={record_id}")[0]


@case("activity.current-visibility-and-deleted-ancestry", ("listActivityRecords", "positive"),
      ("listActivityRecords", "validation"), ("listActivityRecords", "isolation"))
def test_activity_observes_current_visibility(api, control, evidence):
    admin, person, other = (found(api, control) for _ in range(3))
    permissions = ["be_assigned_tasks", "contribute", "see_activity_log", "see_reports"]
    role = create_role(api, admin, "Restricted activity reader", permissions)
    member = add_member(api, admin, person.email, role)
    member2 = add_member(api, admin, other.email, role)
    visible = replace(person, path=admin.path, membership_id=member["id"])
    _, project = hierarchy(api, admin)
    order = create_order(api, admin, project)
    sibling_order = create_order(api, admin, project)
    sibling_comment = create_comment(api, admin, {"type": "work_order", "id": sibling_order["id"]})
    retained = create_task(api, admin, order, assigneeId=visible.membership_id)
    deleted = create_task(api, admin, order, position=2)
    comment = create_comment(api, visible, {"type": "task", "id": deleted["id"]})
    attachment = upload_attachment(api, visible, {"type": "task", "id": deleted["id"]})
    project_attachment = upload_attachment(api, admin, {"type": "project", "id": project["id"]})
    api.operation("deleteTask", 204, token=admin.token, path=task_path(admin, deleted), query="version=1")

    for kind, identity in [("task", deleted["id"]), ("comment", comment["id"]), ("attachment", attachment["id"])]:
        page = activity(api, visible, kind, identity)
        require(page["total"] == 2 and [record["action"] for record in page["items"]] == ["deleted", "created"],
                "Deleted work remains visible through its nearest surviving ancestor")
        newest, oldest = page["items"]
        require(newest["before"] == oldest["after"] and newest["after"] is None and oldest["before"] is None
                and newest["record"] == {"type": kind, "id": identity}, "Creation and deletion preserve typed public values")
        require(all(record["occurredAt"] == record["createdAt"] == record["updatedAt"] for record in page["items"]),
                "Activity timestamps use the command time")
    require(activity(api, visible, "attachment", project_attachment["id"])["total"] == 1,
            "A visible project exposes activity for its direct attachment")
    order_history = activity(api, admin, "work_order", order["id"])
    require(order_history["total"] == 1 and order_history["items"][0]["action"] == "created",
            "Task creation and deletion change the work order version without work order activity")
    for kind, identity in [("work_order", sibling_order["id"]), ("comment", sibling_comment["id"]), ("comment", ABSENT_ID)]:
        require(activity(api, visible, kind, identity) == {"items": [], "offset": 0, "limit": 25, "total": 0},
                "Absent and invisible filters produce identical empty pages despite a visible shared project")

    admin_records = activity(api, admin, "membership", member2["id"])["items"]
    narrow_records = activity(api, visible, "membership", member2["id"])["items"]
    require(len(admin_records) == len(narrow_records) == 1 and admin_records[0]["after"]["email"] == other.email,
            "Membership activity includes the email with the current grant")
    require("email" not in narrow_records[0]["after"]
            and narrow_records[0]["after"] == {key: value for key, value in admin_records[0]["after"].items() if key != "email"},
            "Membership activity withholds email for other active memberships")

    full_work_page = api.operation("listActivityRecords", 200, token=admin.token, path=admin.path,
                                   query="limit=10&offset=1")[0]
    report, = control.execute("""
        WITH report AS (
            INSERT INTO reports (organisation_id, requester_membership_id, from_date, to_date, time_zone, idempotency_key)
            VALUES (:'org', :'member', DATE '2025-01-01', DATE '2025-01-02', 'UTC', gen_random_uuid())
            RETURNING *
        )
        INSERT INTO activity_records (organisation_id, actor_membership_id, action, record_type, record_id, occurred_at, after_values)
        SELECT organisation_id, requester_membership_id, 'requested', 'report', id, now(),
            jsonb_build_object('requesterId', requester_membership_id::text, 'fromDate', from_date, 'toDate', to_date,
                               'timeZone', time_zone, 'projectId', NULL, 'state', state)
        FROM report RETURNING record_id::text
    """, org=admin.path["organisationId"], member=visible.membership_id).splitlines()
    require(activity(api, visible, "report", report)["total"] == 1 and activity(api, admin, "report", report)["total"] == 0,
            "Report activity is limited to its current eligible requester")
    require(api.operation("listActivityRecords", 200, token=admin.token, path=admin.path,
                          query="limit=10&offset=1")[0] == full_work_page,
            "Another member's report does not change the unfiltered activity total or page")
    api.operation("updateRole", 200, token=admin.token, path=role_path(admin, role),
                  payload={"version": role["version"], "permissions": permissions[:-1]})
    require(activity(api, visible, "report", report)["total"] == 0, "Losing see_reports removes access to report activity immediately")

    api.operation("updateTask", 200, token=admin.token, path=task_path(admin, retained),
                  payload={"version": retained["version"], "assigneeId": None})
    for kind, identity in [("task", deleted["id"]), ("comment", comment["id"]), ("attachment", project_attachment["id"])]:
        require(activity(api, visible, kind, identity)["total"] == 0, "Losing work visibility hides all related activity and totals")
    for query in ("recordId=1", "recordType=notification", "offset=2147483648", "limit=0", "recordType=task&recordId=01"):
        reject(api, "listActivityRecords", admin, admin.path, "invalid_parameters", status=400, query=query)
    evidence["witnesses"].update(deletedAncestryVisible=True, membershipEmailWithheld=True, reportRequesterOnly=True,
                                 historicalVisibilityRechecked=True)
