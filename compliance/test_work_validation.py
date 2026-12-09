import pytest

from compliance.directory_fixtures import add_member, found, roles
from compliance.http import require
from compliance.test_tracer import case, problem
from compliance.work_fixtures import (
    TASK_FIELDS, create_order, create_task, hierarchy, order_path, order_payload,
    read_order, reject, task_path, transition,
)


@pytest.fixture
def draft(api, control):
    admin = found(api, control)
    _, project = hierarchy(api, admin)
    order = create_order(api, admin, project)
    task = create_task(api, admin, order)
    return admin, project, order, task


@case("work.validation.path-and-query", ("listWorkOrders", "validation"), ("getWorkOrder", "validation"),
      ("listTasks", "validation"), ("getTask", "validation"), ("deleteTask", "validation"))
def test_path_and_query(api, draft):
    admin, _, order, task = draft
    for operation, path, query in [
        ("listWorkOrders", admin.path, "offset=2147483648&state=active&ownerId=0&overdue=True"),
        ("listWorkOrders", admin.path, "q=+&limit=0&includeArchived=false&includeArchived=true"),
        ("listTasks", order_path(admin, order), "limit=101"),
        ("listTasks", admin.path | {"workOrderId": "01"}, None),
        ("getWorkOrder", admin.path | {"workOrderId": "9223372036854775808"}, None),
        ("getTask", admin.path | {"taskId": "0"}, None),
        ("getTask", task_path(admin, task), "unknown=1"),
        ("deleteTask", task_path(admin, task), None),
        ("deleteTask", task_path(admin, task), "version=01"),
    ]:
        reject(api, operation, admin, path, "invalid_parameters", status=400, query=query)
    reject(api, "listWorkOrders", admin, admin.path, "malformed_request", status=400, query="q=%FF")


@case("work.validation.fields", ("createWorkOrder", "validation"), ("createTask", "validation"),
      ("updateTask", "validation"), ("updateWorkOrder", "validation"), ("transitionTask", "validation"))
def test_fields(api, draft):
    admin, project, order, task = draft
    for operation, path, payload in [
        ("createWorkOrder", admin.path, order_payload(admin, project, title="   ", priority="highest")),
        ("createWorkOrder", admin.path, order_payload(admin, project, dueDate="1900-02-29")),
        ("createWorkOrder", admin.path, order_payload(admin, project, dueDate="0000-01-01")),
        ("createWorkOrder", admin.path, order_payload(admin, project, number=12345)),
        ("createTask", order_path(admin, order), TASK_FIELDS | {"estimatedMinutes": 525601, "position": 0}),
        ("createTask", order_path(admin, order), TASK_FIELDS | {"hourlyRateMinor": "1000000001"}),
        ("createTask", order_path(admin, order), TASK_FIELDS | {"hourlyRateMinor": 100}),
        ("createTask", order_path(admin, order), TASK_FIELDS | {"actualMinutes": 10}),
        ("updateWorkOrder", order_path(admin, order), {"version": 2}),
        ("updateTask", task_path(admin, task), {"version": 1}),
        ("updateTask", task_path(admin, task), {"version": 1, "assigneeId": str(admin.membership_id),
                                              "scheduledStart": "2026-01-01T10:00:00Z"}),
    ]:
        reject(api, operation, admin, path, "validation_failed", status=422, payload=payload)
    for start, end, assignee in [
        ("2026-02-29T10:00:00Z", "2026-03-01T11:00:00Z", admin.membership_id),
        ("2026-01-01T10:00:60Z", "2026-01-01T11:00:00Z", admin.membership_id),
        ("2026-01-01T10:00:00-00:00", "2026-01-01T11:00:00Z", admin.membership_id),
        ("2026-01-01T10:00:00.1234Z", "2026-01-01T11:00:00Z", admin.membership_id),
        ("2026-01-01T10:00:00+01:00", "2026-01-01T09:00:00Z", admin.membership_id),
        ("2026-01-01T10:00:00Z", "2026-01-01T11:00:00Z", None),
        (None, "2026-01-01T11:00:00Z", admin.membership_id),
    ]:
        reject(api, "createTask", admin, order_path(admin, order), "validation_failed", status=422,
               payload=TASK_FIELDS | {"scheduledStart": start, "scheduledEnd": end, "assigneeId": assignee})

    scheduled = create_task(api, admin, order, assigneeId=admin.membership_id,
                            scheduledStart="2026-01-01T10:00:00Z", scheduledEnd="2026-01-01T11:00:00Z")
    reject(api, "updateTask", admin, task_path(admin, scheduled), "validation_failed", status=422,
           payload={"version": 1, "assigneeId": None})
    cleared, _ = api.operation("updateTask", 200, token=admin.token, path=task_path(admin, scheduled),
                               payload={"version": 1, "assigneeId": None, "scheduledStart": None, "scheduledEnd": None})
    require(all(cleared[key] is None for key in ("assignee", "scheduledStart", "scheduledEnd")),
            "Clear the assignee and both endpoints together")
    reject(api, "transitionTask", admin, task_path(admin, task), "lifecycle_conflict",
           payload={"version": 1, "action": "start"})


@case("work.validation.transition-precedence", ("transitionWorkOrder", "validation"),
      ("transitionTask", "validation"))
@pytest.mark.parametrize("operation", ["transitionWorkOrder", "transitionTask"])
def test_transition_precedence(api, control, draft, operation):
    admin, _, order, task = draft
    viewer = found(api, control)
    add_member(api, admin, viewer.email, roles(api, admin)["Viewer"])
    target = order_path(admin, order) if operation == "transitionWorkOrder" else task_path(admin, task)
    for raw, media, problems in [
        (b'{"action":"cancel","version":"bad"}', "text/plain", {403: "forbidden"}),
        (b'{"action":"cancel","version":1,"reason":"Denied"}', "application/json", {403: "forbidden"}),
        (b'{"action":"cancel"}', "application/json", {403: "forbidden", 422: "validation_failed"}),
        (b'{"action":"cancel",', "application/json", {400: "malformed_request"}),
        (b'{"action":"archive","action":"cancel","version":1,"reason":"Denied"}', "application/json",
         {400: "malformed_request", 403: "forbidden"}),
        (b'[]', "application/json", {422: "validation_failed"}),
        (b'{"version":1}', "application/json", {422: "validation_failed"}),
        (b'{"action":0,"version":1}', "application/json", {422: "validation_failed"}),
        (b'{"action":"archive","version":1}', "application/json", {422: "validation_failed"}),
        (b'{"action":"archive","version":1}', "text/plain", {415: "unsupported_media_type"}),
    ]:
        denied, reply = api.operation(operation, tuple(problems), token=viewer.token, path=target, raw=raw, media=media)
        problem(denied, problems[reply.status])

    if operation == "transitionWorkOrder":
        cases = [{"action": "approve", "reason": "Unexpected"}, {"action": "cancel"},
                 {"action": "refuse_sign_off", "reason": "Review", "taskIds": []},
                 {"action": "refuse_sign_off", "reason": "Review", "taskIds": [task["id"]] * 2},
                 {"action": "refuse_sign_off", "reason": "Review", "taskIds": [int(task["id"])]}]
    else:
        cases = [{"action": "start", "reason": "Unexpected"}, {"action": "cancel"},
                 {"action": "finish", "actualMinutes": -1}, {"action": "finish"}]
    for payload in cases:
        reject(api, operation, admin, target, "validation_failed", status=422, payload={"version": 1} | payload)


@case("work.validation.refusal-guards", ("transitionWorkOrder", "validation"))
def test_refusal_references(api, control, draft, observer):
    admin, project, order, _ = draft
    other = create_order(api, admin, project)
    sibling = create_task(api, admin, other)
    target = order_path(admin, order)
    for ids, status, code in [
        (["9223372036854775807"], 404, "not_found"),
        ([sibling["id"]], 409, "stale_version"),
    ]:
        reject(api, "transitionWorkOrder", admin, target, code, status=status,
               payload={"version": 1, "action": "refuse_sign_off", "reason": "Review", "taskIds": ids})

    task = create_task(api, admin, order, assigneeId=admin.membership_id)
    transition(api, admin, read_order(api, admin, order), "approve")
    task = transition(api, admin, task, "start", task=True)
    task = transition(api, admin, task, "finish", task=True, actualMinutes=0)
    # Put the other task in a terminal state so that completion is allowed.
    first, = observer.rows("""
        SELECT id::text, version FROM tasks WHERE work_order_id = :'id' AND state = 'to_do'
    """, id=order["id"])
    transition(api, admin, first, "cancel", task=True, reason="Duplicate inspection")
    completed = transition(api, admin, read_order(api, admin, order), "complete")
    reject(api, "transitionWorkOrder", admin, target, "lifecycle_conflict",
           payload={"version": completed["version"], "action": "refuse_sign_off",
                    "reason": "Review", "taskIds": [task["id"], sibling["id"]]})
    require(read_order(api, admin, order) == completed, "An inapplicable selected task rolls back the entire refusal")
