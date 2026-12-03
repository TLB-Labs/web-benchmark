from concurrent.futures import ThreadPoolExecutor
from time import monotonic

import pytest

from compliance.concurrency import blocked_transactions, wait_for_waiter
from compliance.contribution_fixtures import create_comment
from compliance.directory_fixtures import found, roles
from compliance.http import require
from compliance.isolation import ABSENT_ID
from compliance.job_fixtures import (
    assign, hold_notification, notification_gate, notification_rows, pending, queue_delta, until,
)
from compliance.test_tracer import case, problem
from compliance.test_work_lifecycle import member_as
from compliance.test_work_record_isolation import seeded_access
from compliance.test_work_records import patch
from compliance.work_fixtures import (
    TASK_FIELDS, create_order, create_task, hierarchy, order_path, read_order, reject, task_path, transition,
)


def list_notifications(api, member, query=None):
    return api.operation("listNotifications", 200, token=member.token, path=member.path, query=query)[0]


def mark(api, member, notification=None):
    operation = "markAllNotificationsRead" if notification is None else "markNotificationRead"
    path = member.path if notification is None else member.path | {"notificationId": notification["id"]}
    api.operation(operation, 204, path=path, token=member.token, payload={"read": True})


@case("jobs.notifications.read-and-delivery", ("listNotifications", "positive"),
      ("markAllNotificationsRead", "positive"), ("markNotificationRead", "positive"),
      ("listNotifications", "isolation"), ("markAllNotificationsRead", "isolation"),
      ("markNotificationRead", "isolation"))
def test_notification_delivery_and_reads(api, observer, evidence, notification_work, workers):
    admin, technician, order = notification_work
    org = admin.path["organisationId"]
    workers.idle()
    tasks = []
    arrivals = []
    for index in range(3):
        started = monotonic()
        task = assign(api, notification_work, position=index + 1)
        tasks.append(task)
        page = until(
            lambda: page_if_total(api, technician, index + 1), started + 5,
            "An unloaded assignment notification was not visible within five seconds",
        )
        arrivals.append(round(monotonic() - started, 3))

    def expected_event(task):
        return {
            "type": "task_assigned", "record": {"type": "task", "id": task["id"]},
            "workOrderNumber": order["number"], "workOrderTitle": order["title"], "taskTitle": task["title"],
        }

    items = page["items"]
    require([item["events"] for item in items] == [[expected_event(task)] for task in reversed(tasks)]
            and [item["occurredAt"] for item in items] == [task["createdAt"] for task in reversed(tasks)]
            and all(item["actor"]["id"] == admin.membership_id and item["readAt"] is None for item in items),
            "Assignment notification pages use newest-first order and the command's actor, time and titles")
    require(list_notifications(api, technician, "read=false&limit=1&offset=1")
            == {"items": [items[1]], "total": 3, "limit": 1, "offset": 1},
            "Unread filtering takes effect before pagination and total")
    activity = observer.rows("SELECT id FROM activity_records WHERE organisation_id = :'org' ORDER BY id", org=org)
    require(list_notifications(api, admin)["total"] == 0, "The actor is excluded from recipients")
    reject(api, "markNotificationRead", admin, admin.path | {"notificationId": items[0]["id"]}, "not_found",
           status=404, payload={"read": True})
    mark(api, admin)
    require(list_notifications(api, technician, "read=false")["total"] == 3,
            "Another membership cannot mark these notifications")

    mark(api, technician, items[0])
    first, = list_notifications(api, technician, "read=true")["items"]
    require(first["id"] == items[0]["id"] and first["readAt"] == first["updatedAt"]
            and first["readAt"] >= first["createdAt"] and first["createdAt"] == items[0]["createdAt"],
            "A single mark sets readAt and updatedAt on the selected notification")
    mark(api, technician, first)
    mark(api, technician)
    marked = list_notifications(api, technician, "read=true")
    require(marked["total"] == 3 and marked["items"][0] == first
            and marked["items"][1]["readAt"] == marked["items"][2]["readAt"]
            and all(item["readAt"] == item["updatedAt"] for item in marked["items"]),
            "Mark-all uses one time for the unread snapshot and preserves earlier marks")
    mark(api, technician)
    require(list_notifications(api, technician, "read=true") == marked
            and list_notifications(api, technician, "read=false")["total"] == 0
            and observer.rows("SELECT id FROM activity_records WHERE organisation_id = :'org' ORDER BY id", org=org)
            == activity, "Mark-read retries preserve timestamps and produce no activity records")
    rows = notification_rows(observer, org)
    require(len(rows) == len({row["command_id"] for row in rows}) == 3,
            "Each assignment published one independent batch")
    evidence["witnesses"].update(deliverySeconds=arrivals, expectedMaximumSeconds=5, notificationCount=3)


def page_if_total(api, member, total):
    page = list_notifications(api, member)
    return page if page["total"] == total else None


@case("jobs.notifications.commit-recipients", ("listNotifications", "positive"), ("updateTask", "positive"),
      ("createComment", "positive"))
def test_committed_recipients_and_copies(api, control, observer, evidence, notification_work, workers):
    admin, prior, order = notification_work
    org = admin.path["organisationId"]
    recipient = member_as(api, control, admin, roles(api, admin)["Technician"])
    task = assign(api, notification_work, title="Original task")
    baseline = workers.idle()
    previous = notification_rows(observer, org)
    workers.stop()
    try:
        updated = patch(api, "updateTask", admin.token, task_path(admin, task), task,
                        assigneeId=recipient.membership_id, title="Reassigned task")
        delta = queue_delta(baseline, workers.inspect())
        require(sum(row["queued"] for row in delta.values()) == 1, "Reassignment enqueues one batch for both recipients")
        reject(api, "getWorkOrder", prior, order_path(prior, order), "not_found", status=404)
        comment = create_comment(api, admin, {"type": "task", "id": updated["id"]}, "Private fixture comment")
        other = create_comment(api, admin, {"type": "work_order", "id": order["id"]})
        patch(api, "updateTask", admin.token, task_path(admin, task), updated, title="Later task title")
        patch(api, "updateWorkOrder", admin.token, order_path(admin, order), read_order(api, admin, order),
              title="Later work order title")

        # Change membership state after the batch was committed while the workers are down.
        control.execute("UPDATE memberships SET state = 'suspended' WHERE id = :'id'::bigint;",
                        id=prior.membership_id)
        require(notification_rows(observer, org) == previous and pending(workers.inspect()) == 3,
                "Workers are absent, so the three committed commands remain queued without published effects")
    finally:
        workers.replace()
    workers.idle()
    rows = notification_rows(observer, org)[len(previous):]
    reassignment = [row for row in rows if row["events"][0]["type"] in ("task_assigned", "task_unassigned")]
    require(len(reassignment) == 2 and len({row["command_id"] for row in reassignment}) == 1
            and {(row["recipient"], row["events"][0]["type"]) for row in reassignment}
            == {(prior.membership_id, "task_unassigned"), (recipient.membership_id, "task_assigned")},
            "The original recipient still receives the unassignment when suspended after commit")
    require(all(row["events"][0]["taskTitle"] == "Reassigned task" for row in reassignment),
            "Assignment events contain the task title from their command")
    comments = [row for row in rows if row["events"][0]["type"] == "comment_added"]
    require(len(comments) == 2 and all(row["recipient"] == recipient.membership_id for row in comments)
            and {(row["events"][0]["record"], row["events"][0]["taskTitle"]) for row in comments}
            == {(comment["id"], "Reassigned task"), (other["id"], None)}
            and all(row["events"][0]["orderTitle"] == order["title"] for row in rows),
            "Task and work order comments have the proper event references and copied titles")

    control.execute("UPDATE memberships SET state = 'active' WHERE id = :'id'::bigint;", id=prior.membership_id)
    require(list_notifications(api, prior)["total"] == 2, "Notifications survive loss of access to their work order")
    evidence["witnesses"].update(reassignmentQueueDelta=delta, committedRecipients=2, publishedCommentBatches=2)


@case("jobs.notifications.event-order", ("listNotifications", "positive"), ("transitionWorkOrder", "positive"))
def test_refusal_batch_order(api, control, observer, evidence, workers):
    admin = found(api, control)
    start_roles = roles(api, admin)
    owner = member_as(api, control, admin, start_roles["Manager"])
    viewer = member_as(api, control, admin, start_roles["Viewer"])
    _, project = hierarchy(api, admin)
    order = create_order(api, owner, project)
    tasks = [create_task(api, admin, order, position=i + 1, assigneeId=owner.membership_id) for i in range(2)]
    transition(api, admin, read_order(api, admin, order), "approve")
    for task in tasks:
        task = transition(api, owner, task, "start", task=True)
        transition(api, owner, task, "finish", task=True, actualMinutes=5)
    completed = transition(api, owner, read_order(api, owner, order), "complete")
    baseline = workers.idle()
    org = admin.path["organisationId"]
    require([item["events"][0]["type"] for item in list_notifications(api, admin)["items"]]
            == ["work_order_completed"] and list_notifications(api, viewer)["total"] == 0,
            "Completion reaches sign-off memberships with see_all_work, excluding the actor and Viewers")
    before = notification_rows(observer, org)
    task_ids = sorted(task["id"] for task in tasks)
    workers.stop()
    try:
        transition(api, admin, completed, "refuse_sign_off", taskIds=list(reversed(task_ids)), reason="Fixture reason")
        delta = queue_delta(baseline, workers.inspect())
        require(sum(row["queued"] for row in delta.values()) == 1, "Refusal enqueues exactly one batch")
    finally:
        workers.replace()
    workers.idle()
    after = notification_rows(observer, org)
    require(len(after) == len(before) + 1, "The owner receives one notification for multiple matching events")
    row = after[-1]
    require(row["recipient"] == owner.membership_id and [
        (e["position"], e["type"], e["record"]) for e in row["events"]
    ] == [(1, "task_reopened", task_ids[0]), (2, "task_reopened", task_ids[1]),
          (3, "work_order_sign_off_refused", order["id"])],
            "Events use type order, then ASCII record ID order within each type")
    evidence["witnesses"].update(refusalQueueDelta=delta, orderedEvents=3)


@case("jobs.notifications.lifecycle-recipients", ("listNotifications", "positive"), ("createComment", "positive"),
      ("transitionWorkOrder", "positive"), ("transitionTask", "positive"), ("updateWorkOrder", "positive"))
def test_lifecycle_notification_recipients(api, control, observer, evidence, workers):
    admin = found(api, control)
    start_roles = roles(api, admin)
    owner = member_as(api, control, admin, start_roles["Manager"])
    technician = member_as(api, control, admin, start_roles["Technician"])
    _, project = hierarchy(api, admin)
    first = create_order(api, admin, project)
    task = create_task(api, admin, first, assigneeId=technician.membership_id)
    changed = patch(api, "updateWorkOrder", admin.token, order_path(admin, first), read_order(api, admin, first),
                    ownerId=owner.membership_id)
    transition(api, admin, changed, "approve")
    task = transition(api, technician, task, "start", task=True)
    task = transition(api, technician, task, "block", task=True, reason="Fixture block")
    task = transition(api, technician, task, "unblock", task=True)
    transition(api, technician, task, "finish", task=True, actualMinutes=5)
    completed = transition(api, owner, read_order(api, owner, first), "complete")
    transition(api, admin, completed, "sign_off")

    second = create_order(api, owner, project)
    create_task(api, owner, second, assigneeId=owner.membership_id)
    create_task(api, owner, second, assigneeId=technician.membership_id, position=2)
    done = create_task(api, owner, second, position=3, assigneeId=admin.membership_id)
    transition(api, admin, read_order(api, admin, second), "approve")
    done = transition(api, admin, done, "start", task=True)
    transition(api, admin, done, "finish", task=True, actualMinutes=5)
    comment = create_comment(api, admin, {"type": "work_order", "id": second["id"]})
    # The finished assignee can still see the work order. Cancel as the owner
    # after the comment so the finished assignee is independently excluded.
    transition(api, owner, read_order(api, owner, second), "cancel", reason="Fixture cancellation")
    workers.idle()
    rows = notification_rows(observer, admin.path["organisationId"])

    def recipients(event, record):
        return sorted(
            row["recipient"] for row in rows for item in row["events"]
            if item["type"] == event and item["record"] == record["id"]
        )

    require(recipients("work_order_owner_changed", first) == [owner.membership_id]
            and recipients("work_order_approved", first) == [owner.membership_id]
            and recipients("task_blocked", task) == [owner.membership_id]
            and recipients("work_order_completed", first) == [admin.membership_id]
            and recipients("work_order_signed_off", first) == [owner.membership_id]
            and recipients("work_order_cancelled", second) == [technician.membership_id]
            and recipients("comment_added", comment) == sorted([owner.membership_id, technician.membership_id]),
            "Lifecycle events reach their exact recipients, excluding actors and finished assignees")
    require(all(row["actor"] != row["recipient"] for row in rows),
            "Commands never notify their actor, including a self-assignment")
    evidence["witnesses"].update(eventRecipientSets=7, publicationRows=len(rows))


@case("jobs.notifications.rollback", ("listNotifications", "positive"), ("createTask", "positive"))
def test_notification_enqueue_follows_commit(api, control, observer, attempt, evidence, notification_work, workers):
    admin, technician, order = notification_work
    org = admin.path["organisationId"]
    baseline = workers.idle()
    workers.stop()
    try:
        with notification_gate(control, org, abort_activity=("task", "created")):
            with ThreadPoolExecutor(max_workers=1) as pool, hold_notification(attempt, org, seconds=12) as gate:
                future = pool.submit(
                    api.operation, "createTask", 500, path=order_path(admin, order), token=admin.token,
                    payload=TASK_FIELDS | {"assigneeId": technician.membership_id},
                )
                pid = wait_for_waiter(lambda: blocked_transactions(observer, gate, "tasks", "RowExclusiveLock"), future)
                require(workers.inspect() == baseline and notification_rows(observer, org) == [],
                        "No job effect is visible while the notification-producing command waits at commit")
            body, _ = future.result(timeout=8)
            problem(body, "internal_error")
        require(workers.inspect() == baseline and notification_rows(observer, org) == []
                and read_order(api, admin, order)["version"] == order["version"],
                "The rolled-back assignment leaves no job, notification or work order version change")
        require(observer.rows("""
            SELECT id FROM activity_records
            WHERE organisation_id = :'org' AND record_type = 'task'
        """, org=org) == [], "The rolled-back task leaves no activity record")
    finally:
        workers.replace()
    started = monotonic()
    assign(api, notification_work)
    until(lambda: page_if_total(api, technician, 1), started + 5, "The committed control assignment was not delivered")
    evidence["witnesses"].update(commitGateBackend=pid, rollbackQueueDelta=queue_delta(baseline, baseline))


OPERATIONS = ["listNotifications", "markNotificationRead", "markAllNotificationsRead"]


@pytest.mark.parametrize("operation", [
    pytest.param(op, id=op, marks=pytest.mark.wb_case("notifications.boundary", (op, "isolation"), (op, "validation")))
    for op in OPERATIONS
])
def test_notification_validation_and_boundaries(api, control, observer, seeded_access, notification_work, workers, operation):
    home, foreign, admin_id, suspended, invited = seeded_access
    normal = home | ({"notificationId": ABSENT_ID} if operation == "markNotificationRead" else {})
    revoked = control.token(admin_id)
    api.operation("deleteSession", 204, token=revoked)
    for headers in [{}, {"authorisation": "Bearer invalid"},
                    {"token": control.token(admin_id, expired=True)}, {"token": revoked}]:
        body, _ = api.operation(operation, 401, path=normal, query="unexpected=1", **headers)
        problem(body, "unauthenticated")
    token = control.token(admin_id)
    for org, bearer in [(ABSENT_ID, token), (foreign, token), (home["organisationId"], control.token(suspended)),
                        (home["organisationId"], control.token(invited))]:
        body, _ = api.operation(operation, 404, token=bearer, path=normal | {"organisationId": org}, query="unexpected=1")
        problem(body, "not_found")

    admin, recipient, _ = notification_work
    if operation == "listNotifications":
        for query in ("read=True", "read=0", "read=true&read=false", "offset=-1", "limit=101"):
            reject(api, operation, admin, admin.path, "invalid_parameters", status=400, query=query)
        return

    path = recipient.path
    if operation == "markNotificationRead":
        assign(api, notification_work)
        workers.idle()
        row, = notification_rows(observer, admin.path["organisationId"])
        path |= {"notificationId": row["id"]}
        for target, bearer in [
            (home | {"notificationId": row["id"]}, token),
            (recipient.path | {"notificationId": ABSENT_ID}, recipient.token),
        ]:
            body, _ = api.operation(operation, 404, path=target, token=bearer, payload={})
            problem(body, "not_found")
        reject(api, operation, recipient, path | {"notificationId": "01"}, "invalid_parameters", status=400, payload={})
    for payload, code in [({}, "required"), ({"read": False}, "invalid_value"), ({"read": "true"}, "invalid_type")]:
        body = reject(api, operation, recipient, path, "validation_failed", status=422, payload=payload)
        require(any(item["code"] == code and item["pointer"] == "/read" for item in body["errors"]),
                "The mark-read problem identifies the invalid read field")
