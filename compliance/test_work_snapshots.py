from concurrent.futures import ThreadPoolExecutor

from compliance.concurrency import blocked_transactions, transaction_gate, wait_for_waiter
from compliance.directory_fixtures import found
from compliance.http import require
from compliance.test_tracer import case
from compliance.work_fixtures import (
    create_order, create_task, hierarchy, read_order, reject, task_path, transition,
)


@case("work.tasks.delete-cascade", ("deleteTask", "positive"), ("deleteTask", "validation"))
def test_delete_draft_task_commits_cascade(api, control, observer, attempt, evidence):
    admin = found(api, control)
    _, project = hierarchy(api, admin)
    order = create_order(api, admin, project)
    task = create_task(api, admin, order, assigneeId=admin.membership_id)
    target = task_path(admin, task)
    bindings = {"org": admin.path["organisationId"], "task": task["id"], "member": admin.membership_id}
    control.execute("""
        INSERT INTO comments (organisation_id, task_id, author_membership_id, body)
        VALUES (:'org', :'task', :'member', 'Withheld from activity');
        INSERT INTO attachments (organisation_id, task_id, uploader_membership_id, object_key, file_name,
                                 media_type, size_bytes)
        VALUES (:'org', :'task', :'member', 'disposable-task-fixture/' || :'task', 'inspection.txt', 'text/plain', 10);
    """, **bindings)
    reject(api, "deleteTask", admin, target, "stale_version", query="version=2")

    def committed_counts():
        counts, = observer.rows("""
            SELECT (SELECT count(*) FROM tasks WHERE organisation_id = :'org' AND id = :'task') AS tasks,
                   (SELECT count(*) FROM comments WHERE organisation_id = :'org' AND task_id = :'task') AS comments,
                   (SELECT count(*) FROM attachments WHERE organisation_id = :'org' AND task_id = :'task') AS attachments,
                   (SELECT count(*) FROM activity_records WHERE organisation_id = :'org' AND action = 'deleted') AS deletes
        """, **bindings)
        return counts

    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction_gate(attempt.database, "LOCK TABLE attachments IN SHARE MODE;") as pid:
            pending = worker.submit(api.operation, "deleteTask", 204, token=admin.token, path=target, query="version=1")
            wait_for_waiter(lambda: blocked_transactions(observer, pid), pending)
            require(committed_counts() == {"tasks": 1, "comments": 1, "attachments": 1, "deletes": 0},
                    "The paused delete exposes no uncommitted cascade or activity")
        pending.result(timeout=8)

    require(committed_counts() == {"tasks": 0, "comments": 0, "attachments": 0, "deletes": 3},
            "Task, comment, attachment metadata and deletion activity commit together")
    records = observer.rows("""
        SELECT record_type, parent_type, parent_id::text, work_order_id::text, occurred_at,
               before_values, after_values FROM activity_records
        WHERE organisation_id = :'org' AND action = 'deleted'
    """, **bindings)
    by_type = {row["record_type"]: row for row in records}
    require(len({row["occurred_at"] for row in records}) == 1
            and all(row["after_values"] is None and row["work_order_id"] == order["id"] for row in records)
            and by_type["task"]["parent_type"] == "work_order" and by_type["task"]["parent_id"] == order["id"]
            and by_type["task"]["before_values"]["workOrderId"] == order["id"],
            "Deletion activity retains ancestry and one command time")
    parent = {"type": "task", "id": task["id"]}
    require(by_type["comment"]["before_values"] == {"parent": parent, "authorId": admin.membership_id}
            and by_type["attachment"]["before_values"] == {
                "parent": parent, "uploaderId": admin.membership_id, "fileName": "inspection.txt",
                "mediaType": "text/plain", "sizeBytes": 10,
            }, "Activity retains scoped metadata while withholding comment text")
    draft = read_order(api, admin, order)
    require(draft["version"] == 3 and draft["taskPreview"] == [], "Deleting the task advances the draft once")
    reject(api, "getTask", admin, target, "not_found", status=404)

    remaining = create_task(api, admin, order)
    transition(api, admin, read_order(api, admin, order), "approve")
    reject(api, "deleteTask", admin, task_path(admin, remaining), "lifecycle_conflict", query="version=1")
    evidence["witnesses"].update(deleteWaitObserved=True, deletionActivityRecords=3, atomicCascade=True)


@case("work.orders.list-snapshot", ("listWorkOrders", "positive"))
def test_work_order_list_uses_one_committed_snapshot(api, control, observer, attempt, evidence):
    admin = found(api, control)
    _, project = hierarchy(api, admin)
    order = create_order(api, admin, project)
    bindings = {"org": admin.path["organisationId"], "project": project["id"], "owner": admin.membership_id}

    def page():
        return api.operation("listWorkOrders", 200, token=admin.token, path=admin.path, query="includeArchived=true")[0]

    before = page()
    with ThreadPoolExecutor(max_workers=1) as worker:
        # A separate summary/reference load is blocked after order rows and
        # totals are available. Check the embedded project and page together.
        with transaction_gate(attempt.database, """
            LOCK TABLE projects IN ACCESS EXCLUSIVE MODE;
            UPDATE projects SET name = 'New project name', version = version + 1 WHERE id = :'project';
            WITH counter AS (
                UPDATE work_order_counters SET last_number = last_number + 1
                WHERE organisation_id = :'org' RETURNING last_number
            )
            INSERT INTO work_orders (organisation_id, project_id, owner_membership_id, number, title)
            SELECT :'org', :'project', :'owner', last_number, 'Committed with project name' FROM counter;
        """, commit=True, **bindings) as pid:
            pending = worker.submit(page)
            wait_for_waiter(lambda: blocked_transactions(observer, pid), pending)
        during = pending.result(timeout=8)
    after = page()
    require(before["total"] == 1 and before["items"][0]["id"] == order["id"]
            and after["total"] == len(after["items"]) == 2 and after["items"][1]["id"] == order["id"]
            and all(item["project"]["name"] == "New project name" for item in after["items"]),
            "The next list sees the new work order and the updated project reference")
    require(during in (before, after), "An overlapping list represents one committed page and its references")
    evidence["witnesses"].update(projectLockWait=True, coherentPage=True, nextReadSawCommit=True)


@case("work.orders.detail-snapshot", ("getWorkOrder", "positive"))
def test_work_order_rollup_uses_one_committed_snapshot(api, control, observer, attempt, evidence):
    admin = found(api, control)
    _, project = hierarchy(api, admin)
    order = create_order(api, admin, project)
    create_task(api, admin, order)
    before = read_order(api, admin, order)
    bindings = {"org": admin.path["organisationId"], "id": order["id"]}
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction_gate(attempt.database, """
            LOCK TABLE tasks IN ACCESS EXCLUSIVE MODE;
            UPDATE work_orders SET title = 'New title', version = version + 1, updated_at = now() WHERE id = :'id';
            INSERT INTO tasks (organisation_id, work_order_id, title, position, estimated_minutes, hourly_rate_minor)
            VALUES (:'org', :'id', 'Committed with work order title', 2, 60, 40);
        """, commit=True, **bindings) as pid:
            pending = worker.submit(read_order, api, admin, order)
            wait_for_waiter(lambda: blocked_transactions(observer, pid), pending)
        during = pending.result(timeout=8)
    after = read_order(api, admin, order)
    require(before["estimatedValueMinor"] == "61" and len(before["taskPreview"]) == 1
            and after["estimatedValueMinor"] == "101" and len(after["taskPreview"]) == 2
            and after["version"] == before["version"] + 1 and after["title"] == "New title",
            "The next detail sees the updated work order and its task values")
    require(during in (before, after), "An overlapping detail uses one version, roll-up and task preview")
    evidence["witnesses"].update(taskLockWait=True, coherentDetail=True, nextReadSawCommit=True)
