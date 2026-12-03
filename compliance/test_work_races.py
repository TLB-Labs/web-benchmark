from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from compliance.concurrency import blocked_transactions, transaction_gate, wait_for_waiter, witnessed_race
from compliance.directory_fixtures import add_member, found, roles
from compliance.http import require
from compliance.test_tracer import case, problem
from compliance.work_fixtures import (
    TASK_FIELDS, create_order, create_task, hierarchy, order_path, order_payload,
    read_order, read_task, reject, task_path, transition,
)


def order_transition(api, admin, order, action, **fields):
    return api.operation("transitionWorkOrder", (200, 409), token=admin.token, path=order_path(admin, order),
                         payload={"version": order["version"], "action": action} | fields)


def assert_race(results, code):
    statuses = [reply.status for _, reply in results]
    require(sorted(statuses) == [200, 409], "Exactly one command commits at the contested boundary")
    winner = statuses.index(200)
    problem(results[1 - winner][0], code)
    return winner


@case("work.races.approval-budget", ("transitionWorkOrder", "validation"), ("createTask", "validation"),
      ("updateTask", "validation"), ("updateProject", "validation"))
def test_simultaneous_approvals_and_subsequent_budget_guards(api, control, observer, attempt, evidence):
    admin = found(api, control)
    _, project = hierarchy(api, admin, budget="100")
    orders = [create_order(api, admin, project, title=f"Draft {i}") for i in range(2)]
    reject(api, "transitionWorkOrder", admin, order_path(admin, orders[0]), "lifecycle_conflict",
           payload={"version": 1, "action": "approve"})
    tasks = [create_task(api, admin, order) for order in orders]
    drafts = [read_order(api, admin, order) for order in orders]
    gate = transaction_gate(attempt.database, r"SELECT id FROM projects WHERE id = :'id' FOR UPDATE \gset",
                            id=project["id"])
    results = witnessed_race(
        [partial(order_transition, api, admin, draft, "approve") for draft in drafts],
        gate=gate, observe=lambda pid: blocked_transactions(observer, pid), evidence=evidence,
    )
    winner = assert_race(results, "budget_exceeded")
    approved = results[winner][0]
    require(approved["version"] == 3 and approved["state"] == "approved"
            and read_order(api, admin, drafts[1 - winner]) == drafts[1 - winner],
            "Only the winning draft advances")
    records = observer.rows("""
        SELECT record_id::text, before_values, after_values FROM activity_records
        WHERE organisation_id = :'org' AND record_type = 'work_order' AND action = 'approved'
    """, org=admin.path["organisationId"])
    require(records == [{"record_id": approved["id"], "before_values": {"state": "draft"},
                         "after_values": {"state": "approved"}}], "Only the winner commits activity")
    task = tasks[winner]
    reject(api, "createTask", admin, order_path(admin, approved), "budget_exceeded", payload=TASK_FIELDS)
    reject(api, "updateTask", admin, task_path(admin, task), "budget_exceeded",
           payload={"version": task["version"], "estimatedMinutes": 60})
    project_path = admin.path | {"projectId": project["id"]}
    reject(api, "updateProject", admin, project_path, "budget_exceeded",
           payload={"version": project["version"], "budgetMinor": "60"})
    require(read_task(api, admin, task) == task and read_order(api, admin, approved) == approved,
            "Rejected task addition and re-estimation preserve the approved order and task")
    view, _ = api.operation("getProject", 200, token=admin.token, path=project_path)
    require(view["committedMinor"] == "61" and view["remainingMinor"] == "39"
            and view["workOrderCountsByState"]["approved"] == view["workOrderCountsByState"]["draft"] == 1,
            "One approved value commits within the project budget")
    evidence["witnesses"].update(approvedOrders=1, approvalActivityRecords=1, rejectedBudgetChanges=3)


@case("work.races.schedule-overlap", ("updateTask", "validation"), ("updateTask", "positive"),
      ("createTask", "validation"))
def test_simultaneous_overlapping_schedules(api, control, observer, attempt, evidence):
    admin, foreign = found(api, control), found(api, control)
    _, first_project = hierarchy(api, admin)
    _, second_project = hierarchy(api, admin)
    first = create_order(api, admin, first_project)
    second = create_order(api, admin, second_project)
    tasks = [create_task(api, admin, order) for order in (first, second)]
    window = {"scheduledStart": "2026-03-01T09:00:00.100Z", "scheduledEnd": "2026-03-01T09:00:00.300Z"}
    assignment = {"assigneeId": admin.membership_id} | window

    def schedule(task):
        return api.operation("updateTask", (200, 409), token=admin.token, path=task_path(admin, task),
                             payload={"version": 1} | assignment)

    gate = transaction_gate(attempt.database, r"SELECT id FROM memberships WHERE id = :'id' FOR UPDATE \gset",
                            id=admin.membership_id)
    results = witnessed_race(
        [partial(schedule, task) for task in tasks],
        gate=gate, observe=lambda pid: blocked_transactions(observer, pid), evidence=evidence,
    )
    winner = assert_race(results, "schedule_overlap")
    orders = [read_order(api, admin, order) for order in (first, second)]
    require(orders[winner]["version"] == 3 and orders[1 - winner]["version"] == 2
            and read_task(api, admin, tasks[1 - winner]) == tasks[1 - winner],
            "Only the winning task and work order versions advance")
    reject(api, "createTask", admin, order_path(admin, orders[1 - winner]), "schedule_overlap",
           payload=TASK_FIELDS | assignment)
    adjacent, _ = api.operation("updateTask", 200, token=admin.token, path=task_path(admin, tasks[1 - winner]),
                                payload={"version": 1, "assigneeId": admin.membership_id,
                                         "scheduledStart": window["scheduledEnd"],
                                         "scheduledEnd": "2026-03-01T09:00:00.500Z"})
    require(adjacent["scheduledStart"] == results[winner][0]["scheduledEnd"], "Adjacent half-open intervals fit")
    separate = found(api, control)
    second_assignee = add_member(api, admin, separate.email, roles(api, admin)["Technician"])
    create_task(api, admin, first, **window, assigneeId=second_assignee["id"])
    # A shared user can be assigned in two organisations at the same instant.
    member = add_member(api, foreign, admin.email, roles(api, foreign)["Technician"])
    _, foreign_project = hierarchy(api, foreign)
    create_task(api, foreign, create_order(api, foreign, foreign_project), **window, assigneeId=member["id"])
    evidence["witnesses"].update(successfulContenders=1, adjacentScheduleAccepted=True,
                                 separateMembershipAccepted=True, separateOrganisationAccepted=True)


@case("work.races.stale-cancellation", ("transitionWorkOrder", "positive"), ("updateWorkOrder", "validation"),
      ("transitionWorkOrder", "validation"), ("updateTask", "validation"))
def test_task_edit_and_work_order_cancellation_race(api, control, observer, attempt, evidence):
    admin = found(api, control)
    _, project = hierarchy(api, admin)
    order = create_order(api, admin, project)
    done, unfinished, blocked = [create_task(api, admin, order, assigneeId=admin.membership_id) for _ in range(3)]
    transition(api, admin, read_order(api, admin, order), "approve")
    done = transition(api, admin, done, "start", task=True)
    done = transition(api, admin, done, "finish", task=True, actualMinutes=40)
    blocked = transition(api, admin, blocked, "start", task=True)
    blocked = transition(api, admin, blocked, "block", task=True, reason="Waiting for access")
    current = read_order(api, admin, order)
    reason = "Site closed"

    def edit():
        return api.operation("updateTask", (200, 409), token=admin.token, path=task_path(admin, unfinished),
                             payload={"version": 1, "position": 2})

    gate = transaction_gate(attempt.database, r"SELECT id FROM projects WHERE id = :'id' FOR UPDATE \gset",
                            id=project["id"])
    results = witnessed_race(
        [edit, partial(order_transition, api, admin, current, "cancel", reason=reason)],
        gate=gate, observe=lambda pid: blocked_transactions(observer, pid), evidence=evidence,
    )
    winner = assert_race(results, "stale_version")
    if winner == 0:
        edited, _ = results[0]
        advanced = read_order(api, admin, order)
        require(advanced["version"] == current["version"] + 1, "Task edit stales the prior work order view")
        reject(api, "updateWorkOrder", admin, order_path(admin, order), "stale_version",
               payload={"version": current["version"], "title": "Stale update"})
        cancelled = transition(api, admin, advanced, "cancel", reason=reason)
        unfinished = edited
    else:
        cancelled = results[1][0]
        advanced = current
    require(cancelled["version"] == advanced["version"] + 1 and cancelled["state"] == "cancelled"
            and cancelled["estimatedValueMinor"] == "61" and read_task(api, admin, done) == done,
            "Cancellation advances once and preserves finished work")
    for previous in (unfinished, blocked):
        task = read_task(api, admin, previous)
        require(task["version"] == previous["version"] + 1 and task["state"] == "cancelled"
                and task["lastReason"] == reason and task["updatedAt"] == cancelled["updatedAt"],
                "Every unfinished task advances and stores the cancellation reason")
    activity = observer.rows("""
        SELECT record_type, occurred_at, after_values ->> 'lastReason' AS reason
        FROM activity_records WHERE organisation_id = :'org' AND work_order_id = :'id' AND action = 'cancelled'
    """, org=admin.path["organisationId"], id=order["id"])
    require(sorted(row["record_type"] for row in activity) == ["task", "task", "work_order"]
            and len({row["occurred_at"] for row in activity}) == 1 and all(row["reason"] == reason for row in activity),
            "The cancellation and cascade activity share one committed command time")
    view, _ = api.operation("getProject", 200, token=admin.token, path=admin.path | {"projectId": project["id"]})
    require(view["committedMinor"] == "61" and view["actualValueMinor"] == "81",
            "Done tasks in a cancelled work order retain committed and actual value")
    evidence["witnesses"].update(staleCommands=1, cancelledTasks=2, cancellationActivityRecords=3)


@case("work.races.numbering-rollback", ("createWorkOrder", "positive"))
def test_create_rollback_restores_work_order_number(api, control, observer, attempt, evidence):
    admin = found(api, control)
    _, project = hierarchy(api, admin)
    original = create_order(api, admin, project)
    org = admin.path["organisationId"]

    def create(title, expected):
        return api.operation("createWorkOrder", expected, token=admin.token, path=admin.path,
                             payload=order_payload(admin, project, title=title))

    with ThreadPoolExecutor(max_workers=1) as writer:
        failed_pid = None

        @contextmanager
        def abort_create():
            nonlocal failed_pid
            # Hold activity insertion after the counter update and work order
            # insert. Other creates must wait on the in-flight command.
            with transaction_gate(attempt.database, "LOCK TABLE activity_records IN SHARE MODE;") as gate_pid:
                pending = writer.submit(create, "Aborted allocation", (500, 503))
                failed_pid = wait_for_waiter(lambda: blocked_transactions(
                    observer, gate_pid, "work_order_counters", "RowExclusiveLock",
                ), pending)
                locks = observer.rows("""
                    SELECT relation::regclass::text AS relation, mode, granted
                    FROM pg_locks WHERE pid = :'pid' AND relation IN
                        ('work_orders'::regclass, 'activity_records'::regclass)
                """, pid=failed_pid)
                require({"relation": "work_orders", "mode": "RowExclusiveLock", "granted": True} in locks
                        and {"relation": "activity_records", "mode": "RowExclusiveLock", "granted": False} in locks,
                        "The aborted command holds the work order write lock and waits before activity commits")
                try:
                    yield gate_pid
                finally:
                    ended = control.execute("SELECT pg_terminate_backend(:'pid'::integer, 4000);", pid=failed_pid)
                    require(ended == "t", "The blocked request's PostgreSQL transaction was terminated")
                body, reply = pending.result(timeout=8)
                problem(body, "internal_error" if reply.status == 500 else "service_unavailable")

        results = witnessed_race(
            [partial(create, "First surviving create", 201), partial(create, "Second surviving create", 201)],
            gate=abort_create(),
            observe=lambda pid: [row for row in blocked_transactions(observer, pid) if row["pid"] != failed_pid],
            evidence=evidence,
        )

    next_numbers = sorted(body["number"] for body, _ in results)
    require(next_numbers == [original["number"] + 1, original["number"] + 2],
            "Both committed creates receive contiguous numbers after the rollback")
    rows, = observer.rows("""
        SELECT last_number, (SELECT count(*) FROM work_orders w WHERE w.organisation_id = c.organisation_id) AS orders,
           (SELECT count(*) FROM activity_records a WHERE a.organisation_id = c.organisation_id
                 AND a.record_type = 'work_order' AND a.action = 'created') AS activities
        FROM work_order_counters c WHERE organisation_id = :'org'
    """, org=org)
    require(rows == {"last_number": next_numbers[-1], "orders": 3, "activities": 3},
            "The aborted command leaves neither a work order nor activity or a skipped number")
    transition(api, admin, original, "cancel", reason="Site unavailable")
    next_order = create_order(api, admin, project)
    other = found(api, control)
    _, other_project = hierarchy(api, other)
    independent = create_order(api, other, other_project)
    require(next_order["number"] == next_numbers[-1] + 1 and independent["number"] == 1,
            "Cancellation retains its number and each organisation has a separate sequence")
    evidence["witnesses"].update(abortedBeforeCommit=True, committedCreates=2, contiguousNumbers=True)
