from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from urllib.parse import urlencode

from compliance.concurrency import blocked_transactions, transaction_gate, wait_for_waiter
from compliance.directory_fixtures import add_member, create_role, found, roles
from compliance.http import require
from compliance.test_tracer import case
from compliance.test_work_records import patch
from compliance.work_fixtures import (
    TASK_FIELDS, create_order, create_task, hierarchy, order_path, order_payload,
    read_order, read_task, reject, task_path, transition,
)


def member_as(api, control, owner, role):
    account = found(api, control)
    member = add_member(api, owner, account.email, role)
    return replace(account, path=owner.path, membership_id=member["id"])


@case("journey.dispatch-and-approval-round", ("listWorkOrders", "positive"), ("createWorkOrder", "positive"),
      ("getWorkOrder", "positive"), ("createTask", "positive"), ("updateTask", "positive"),
      ("transitionWorkOrder", "positive"), ("getTask", "positive"), ("listTasks", "positive"))
def test_dispatch_and_approval_round(api, control, observer, evidence):
    admin = found(api, control)
    starting = roles(api, admin)
    manager = member_as(api, control, admin, starting["Manager"])
    technician = member_as(api, control, admin, starting["Technician"])
    customer, project = hierarchy(api, admin, budget="62")
    customers, _ = api.operation("listCustomers", 200, token=manager.token, path=manager.path, query="q=LIBRARY")
    projects, _ = api.operation("listProjects", 200, token=manager.token, path=manager.path,
                                query=urlencode({"customerId": customer["id"]}))
    require([x["id"] for x in customers["items"]] == [customer["id"]]
            and [x["id"] for x in projects["items"]] == [project["id"]], "Dispatch finds the customer and project")
    order = create_order(api, manager, project, title="  Inspect lighting  ", description="Room A\r\nRoom B")
    require(order["number"] == 1 and order["title"] == "Inspect lighting" and order["priority"] == "normal"
            and order["description"] == "Room A\nRoom B" and order["taskPreview"] == []
            and order["project"]["customer"] == {"id": customer["id"], "name": customer["name"]},
            "Draft includes its number, defaults and nested project and customer")

    first = create_task(api, manager, order, position=2)
    second = create_task(api, manager, order, title="Check switches", position=1, hourlyRateMinor="1",
                         assigneeId=technician.membership_id,
                         scheduledStart="2026-02-01T10:00:00Z", scheduledEnd="2026-02-01T11:00:00Z")
    first = patch(api, "updateTask", manager.token, task_path(manager, first), first,
                  assigneeId=technician.membership_id,
                  scheduledStart="2026-02-01T10:00:00+01:00", scheduledEnd="2026-02-01T11:00:00+01:00")
    require(first["scheduledStart"] == "2026-02-01T09:00:00.000Z"
            and first["scheduledEnd"] == second["scheduledStart"]
            and first["estimatedValueMinor"] == "61" and second["estimatedValueMinor"] == "1"
            and first["actualValueMinor"] is None, "Adjacent schedules use instants and values round per task")
    repeat = patch(api, "updateTask", manager.token, task_path(manager, first), first,
                   scheduledStart="2026-02-01T09:00:00.000Z", scheduledEnd="2026-02-01T10:00:00Z")
    require(repeat == first and read_task(api, technician, first) == first, "Equivalent instants preserve the task version")
    draft = read_order(api, manager, order)
    require(draft["version"] == 4 and draft["estimatedValueMinor"] == "62" and draft["progressPercent"] == 0,
            "Every task change advances its work order and rolls up exact estimated value")
    page, _ = api.operation("listTasks", 200, token=technician.token, path=order_path(technician, order), query="limit=1")
    require(page == {"items": [second], "offset": 0, "limit": 1, "total": 2},
            "The assignee sees the whole task collection in task order")
    project_path = manager.path | {"projectId": project["id"]}
    budget, _ = api.operation("getProject", 200, token=manager.token, path=project_path)
    require(budget["remainingMinor"] == "62" and budget["committedMinor"] == "0", "Drafts leave the budget available")
    approved = transition(api, manager, draft, "approve")
    budget, _ = api.operation("getProject", 200, token=manager.token, path=project_path)
    require(approved["state"] == "approved" and approved["version"] == 5 and budget["committedMinor"] == "62"
            and budget["remainingMinor"] == "0", "Approval commits the estimated value")
    page, _ = api.operation("listWorkOrders", 200, token=manager.token, path=manager.path,
                            query=urlencode({"state": "approved", "assigneeId": technician.membership_id}))
    require(page["total"] == 1 and page["items"][0]["id"] == order["id"], "Dispatch finds the approved work order")
    records = observer.rows("""
        SELECT record_type, action, actor_membership_id::text AS actor, before_values, after_values,
               occurred_at = created_at AND occurred_at = updated_at AS one_time
        FROM activity_records WHERE organisation_id = :'org' AND work_order_id = :'order' ORDER BY id
    """, org=admin.path["organisationId"], order=order["id"])
    require([(r["record_type"], r["action"]) for r in records] ==
            [("work_order", "created"), ("task", "created"), ("task", "created"), ("task", "updated"),
             ("work_order", "approved")]
            and all(r["actor"] == manager.membership_id and r["one_time"] for r in records)
            and records[-1]["before_values"] == {"state": "draft"}
            and records[-1]["after_values"] == {"state": "approved"},
            "Record effective changes with the dispatch membership and command time")
    evidence["witnesses"].update(activityRecords=len(records), adjacentSchedules=True, noOpPreservedVersions=True)


@case("journey.managers-sign-off-round", ("transitionWorkOrder", "positive"), ("transitionTask", "positive"),
      ("transitionWorkOrder", "validation"), ("transitionTask", "validation"), ("updateWorkOrder", "validation"),
      ("updateTask", "validation"))
def test_managers_sign_off_round(api, control, observer, attempt, evidence):
    admin = found(api, control)
    starting = roles(api, admin)
    manager = member_as(api, control, admin, starting["Manager"])
    technician = member_as(api, control, admin, starting["Technician"])
    _, project = hierarchy(api, admin, budget="200")
    order = create_order(api, admin, project)
    assigned = {"assigneeId": technician.membership_id}
    first = create_task(api, admin, order, **assigned,
                        scheduledStart="2026-02-01T09:00:00Z", scheduledEnd="2026-02-01T10:00:00Z")
    second = create_task(api, admin, order, **assigned, position=2)
    cancelled = create_task(api, admin, order, position=3)
    cancelled = transition(api, admin, cancelled, "cancel", task=True, reason="Already inspected")
    draft = read_order(api, admin, order)
    approved = transition(api, admin, draft, "approve")
    first = transition(api, technician, first, "start", task=True)
    started = read_order(api, admin, order)
    require(started["state"] == "in_progress" and started["version"] == approved["version"] + 1,
            "First task start changes and advances the work order exactly once")
    reject(api, "transitionWorkOrder", manager, order_path(manager, order), "lifecycle_conflict",
           payload={"version": started["version"], "action": "complete"})
    first = transition(api, technician, first, "block", task=True, reason="Waiting\r\nfor access")
    first = transition(api, technician, first, "unblock", task=True)
    require(first["lastReason"] == "Waiting\nfor access", "Unblock preserves the normalised block reason")
    first = transition(api, technician, first, "finish", task=True, actualMinutes=120)
    second = transition(api, technician, second, "start", task=True)
    second = transition(api, technician, second, "finish", task=True, actualMinutes=30)
    page, _ = api.operation("listWorkOrders", 200, token=manager.token, path=manager.path,
                            query="state=in_progress&overdue=false")
    require([x["id"] for x in page["items"]] == [order["id"]], "Manager finds the work order in the sign-off queue")
    detail = read_order(api, manager, order)
    require(detail["estimatedValueMinor"] == "122" and detail["actualValueMinor"] == "303"
            and detail["progressPercent"] == 100 and read_task(api, manager, first) == first
            and first["actualValueMinor"] == "242", "Manager reviews the finished tasks and actual value")
    completed = transition(api, manager, detail, "complete")
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction_gate(attempt.database, "LOCK TABLE activity_records IN SHARE MODE;") as pid:
            pending = worker.submit(transition, api, manager, completed, "refuse_sign_off",
                                    taskIds=[first["id"]], reason="Recheck fittings")
            wait_for_waiter(lambda: blocked_transactions(observer, pid), pending)
            require(read_order(api, manager, order) == completed and read_task(api, manager, first) == first,
                    "Refusal and task reopening remain invisible while the command is paused")
        refused = pending.result(timeout=8)
    reopened = read_task(api, manager, first)
    require(refused["state"] == "in_progress" and refused["version"] == completed["version"] + 1
            and refused["lastReason"] == "Recheck fittings" and refused["progressPercent"] == 50
            and reopened["version"] == first["version"] + 1 and reopened["state"] == "in_progress"
            and reopened["assignee"] == first["assignee"] and reopened["lastReason"] == refused["lastReason"]
            and all(reopened[key] is None for key in ("actualMinutes", "actualValueMinor", "scheduledStart", "scheduledEnd"))
            and read_task(api, manager, second) == second and read_task(api, manager, cancelled) == cancelled,
            "Refusing sign-off reopens precisely the selected task, retaining its assignee")
    reject(api, "updateTask", manager, task_path(manager, first), "stale_version",
           payload={"version": first["version"], "title": "Stale details"})
    reject(api, "updateTask", manager, task_path(manager, reopened), "lifecycle_conflict",
           payload={"version": reopened["version"], "estimatedMinutes": 50})
    transition(api, technician, reopened, "finish", task=True, actualMinutes=40)
    corrected = read_order(api, manager, order)
    completed = transition(api, manager, corrected, "complete")
    closed = transition(api, manager, completed, "sign_off")
    require(closed["closedAt"] == closed["updatedAt"] and closed["state"] == "closed"
            and closed["lastReason"] == refused["lastReason"] and closed["progressPercent"] == 100,
            "Sign-off fixes the closed time and preserves the last reason")
    for version, code in [(completed["version"], "stale_version"), (closed["version"], "lifecycle_conflict")]:
        reject(api, "updateWorkOrder", manager, order_path(manager, order), code,
               payload={"version": version, "title": "Final state"})
    rows = observer.rows("""
        SELECT w.closed_at = a.occurred_at AS one_time, w.approved_at < w.closed_at AS kept_approval
        FROM work_orders w JOIN activity_records a ON a.work_order_id = w.id AND a.action = 'signed_off'
        WHERE w.organisation_id = :'org' AND w.id = :'id'
    """, org=admin.path["organisationId"], id=order["id"])
    require(rows == [{"one_time": True, "kept_approval": True}], "Closed and first approval time persist")
    records = observer.rows("""
        SELECT record_type, occurred_at, after_values ->> 'lastReason' AS reason
        FROM activity_records WHERE organisation_id = :'org' AND work_order_id = :'id'
          AND action IN ('reopened', 'refused_sign_off')
    """, org=admin.path["organisationId"], id=order["id"])
    require(sorted(row["record_type"] for row in records) == ["task", "work_order"]
            and len({row["occurred_at"] for row in records}) == 1
            and all(row["reason"] == refused["lastReason"] for row in records),
            "Refusal and task reopening share one committed activity time")
    evidence["witnesses"].update(selectedTasksReopened=1, refusalWaitObserved=True,
                                 signOffAndClosedTimeCommittedTogether=True)


@case("work.orders.filters-and-preview", ("listWorkOrders", "positive"), ("listWorkOrders", "isolation"),
      ("getWorkOrder", "positive"), ("getWorkOrder", "isolation"), ("listTasks", "positive"),
      ("updateWorkOrder", "positive"), ("createWorkOrder", "validation"))
def test_filters_overdue_and_preview(api, control):
    admin = found(api, control)
    customer, project = hierarchy(api, admin)
    order = create_order(api, admin, project, title="Mixed-%_!\\É", priority="high", dueDate="2026-01-01")
    other = create_order(api, admin, project, title="Mixed-XZ!\\é", dueDate="2026-01-02")
    require(not order["overdue"], "Due today in Europe/London is not overdue")
    settings, _ = api.operation("getOrganisation", 200, token=admin.token, path=admin.path)
    patch(api, "updateOrganisation", admin.token, admin.path, settings, timeZone="Pacific/Kiritimati")
    late = read_order(api, admin, order)
    require(late["overdue"] and late["version"] == order["version"] and late["updatedAt"] == order["updatedAt"],
            "The same instant crosses the due-date boundary in the organisation time zone")
    changed = patch(api, "updateWorkOrder", admin.token, order_path(admin, order), late, description="First\rSecond")
    require(changed["version"] == 2 and changed["description"] == "First\nSecond", "Edit work order details")
    require(patch(api, "updateWorkOrder", admin.token, order_path(admin, order), changed,
                  description="First\r\nSecond") == changed, "Equivalent patches preserve the work order version")
    tasks = [create_task(api, admin, order, position=1, assigneeId=admin.membership_id) for _ in range(11)]
    expected = sorted(tasks, key=lambda task: task["id"])
    detail = read_order(api, admin, order)
    require(detail["version"] == 13 and detail["estimatedValueMinor"] == "671"
            and [task["id"] for task in detail["taskPreview"]] == [task["id"] for task in expected[:10]]
            and all(task["assignee"] == tasks[0]["assignee"] for task in detail["taskPreview"]),
            "Detail limits shallow preview in task order and calculates value from every task")
    page, _ = api.operation("listTasks", 200, token=admin.token, path=order_path(admin, order), query="offset=10")
    require(page == {"items": expected[10:], "offset": 10, "limit": 25, "total": 11}, "Page beyond the preview")

    def listed(expected_orders, *, total=None, **filters):
        page, _ = api.operation("listWorkOrders", 200, token=admin.token, path=admin.path, query=urlencode(filters))
        require([item["id"] for item in page["items"]] == [x["id"] for x in expected_orders]
                and page["total"] == (len(expected_orders) if total is None else total),
                "Work order summaries reflect the matching page and total")
        return page["items"]

    listed([other, order])
    listed([order], q=str(order["number"]))
    items = listed([order], q="  miXED-%_!\\É  ", overdue="true", state="draft", priority="high",
                   projectId=project["id"], ownerId=admin.membership_id, assigneeId=admin.membership_id)
    require(items[0]["project"] == {"id": project["id"], "name": project["name"]} and items[0]["overdue"],
            "Summaries use shallow project references and local overdue status")
    listed([other], overdue="false")
    listed([], total=2, offset=2147483647)
    for key in ("projectId", "assigneeId", "ownerId"):
        listed([], **{key: "9223372036854775807"})
    for item in (detail, other):
        transition(api, admin, item, "cancel", reason="Site unavailable")
    project_path = admin.path | {"projectId": project["id"]}
    patch(api, "updateProject", admin.token, project_path, project, state="archived")
    patch(api, "updateCustomer", admin.token, admin.path | {"customerId": customer["id"]}, customer, state="archived")
    listed([])
    listed([other, order], includeArchived="true", overdue="false")
    require(read_order(api, admin, order)["state"] == "cancelled", "Archived ancestors preserve direct reads")
    reject(api, "createWorkOrder", admin, admin.path, "lifecycle_conflict", payload=order_payload(admin, project))


@case("work.orders.restricted-owner", ("createWorkOrder", "positive"), ("createWorkOrder", "isolation"),
      ("updateWorkOrder", "positive"), ("updateTask", "positive"), ("listWorkOrders", "isolation"),
      ("createWorkOrder", "validation"), ("updateWorkOrder", "validation"), ("createTask", "validation"))
def test_response_visibility_and_assignment_eligibility(api, control, observer):
    admin = found(api, control)
    custom = create_role(api, admin, "Dispatcher", ["manage_work_orders", "own_work_orders", "be_assigned_tasks"])
    dispatcher = member_as(api, control, admin, custom)
    _, project = hierarchy(api, admin)
    anchor = create_order(api, admin, project, ownerId=dispatcher.membership_id)
    payload = order_payload(admin, project, title="Invisible after create")
    body, response = api.operation("createWorkOrder", 201, token=dispatcher.token, path=dispatcher.path, payload=payload)
    require(body is None and response.header("Location") is None, "Invisible work order creation is bodyless")
    hidden, = observer.rows("""
        SELECT id::text, number FROM work_orders WHERE organisation_id = :'org' AND title = 'Invisible after create'
    """, org=admin.path["organisationId"])
    require(hidden["number"] == 2, "A bodyless create issues a permanent number")
    page, _ = api.operation("listWorkOrders", 200, token=dispatcher.token, path=dispatcher.path)
    require(page["total"] == 1 and [x["id"] for x in page["items"]] == [anchor["id"]],
            "Ownership exposes only the visible work order under the project")
    viewer = add_member(api, admin, "work-order-viewer@example.test", roles(api, admin)["Viewer"])
    reject(api, "createWorkOrder", admin, admin.path, "assignment_ineligible",
           payload=payload | {"ownerId": viewer["id"]})
    reject(api, "updateWorkOrder", admin, order_path(admin, anchor), "assignment_ineligible",
           payload={"version": anchor["version"], "ownerId": viewer["id"]})
    reject(api, "createTask", admin, order_path(admin, anchor), "assignment_ineligible",
           payload=TASK_FIELDS | {"assigneeId": viewer["id"]})

    task = create_task(api, admin, hidden, assigneeId=dispatcher.membership_id)
    api.operation("updateTask", 204, token=dispatcher.token, path=task_path(dispatcher, task),
                  payload={"version": 1, "assigneeId": None})
    reject(api, "getTask", dispatcher, task_path(dispatcher, task), "not_found", status=404)
    require(read_task(api, admin, task)["assignee"] is None, "Unassignment commits when response visibility is lost")
    api.operation("updateWorkOrder", 204, token=dispatcher.token, path=order_path(dispatcher, anchor),
                  payload={"version": 1, "ownerId": admin.membership_id})
    reject(api, "getWorkOrder", dispatcher, order_path(dispatcher, anchor), "not_found", status=404)
    require(read_order(api, admin, anchor)["owner"]["id"] == admin.membership_id, "Owner change commits with 204")
