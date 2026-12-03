from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from compliance.concurrency import blocked_transactions, transaction_gate, wait_for_waiter
from compliance.directory_fixtures import add_member, found, roles
from compliance.http import require
from compliance.test_tracer import case
from compliance.work_fixtures import create_order, create_task, hierarchy, read_order, reject, transition


def dashboard(api, actor):
    return api.operation("getDashboard", 200, token=actor.token, path=actor.path)[0]


@case("dashboard.visible-active-hierarchy", ("getDashboard", "positive"), ("getDashboard", "validation"),
      ("getDashboard", "isolation"))
def test_visible_dashboard_and_local_overdue(api, control):
    admin, person = found(api, control), found(api, control)
    role_catalogue = roles(api, admin)
    member = add_member(api, admin, person.email, role_catalogue["Technician"])
    technician = replace(person, path=admin.path, membership_id=member["id"])
    # The pinned noon observation is already 2 January in Kiritimati.
    api.operation("updateOrganisation", 200, token=admin.token, path=admin.path,
                  payload={"version": 1, "timeZone": "Pacific/Kiritimati"})
    _, shared_project = hierarchy(api, admin)
    hierarchy(api, admin)
    visible = create_order(api, admin, shared_project, dueDate="2026-01-01")
    create_task(api, admin, visible, assigneeId=technician.membership_id)
    sibling = create_order(api, admin, shared_project, dueDate="2026-01-02")
    create_task(api, admin, sibling)
    hidden_customer, archived = hierarchy(api, admin)
    cancelled = create_order(api, admin, archived, dueDate="2026-01-01")
    create_task(api, admin, cancelled, assigneeId=technician.membership_id)
    transition(api, admin, read_order(api, admin, cancelled), "cancel", reason="No work")
    api.operation("updateProject", 200, token=admin.token, path=admin.path | {"projectId": archived["id"]},
                  payload={"version": archived["version"], "state": "archived"})
    api.operation("updateCustomer", 200, token=admin.token, path=admin.path | {"customerId": hidden_customer["id"]},
                  payload={"version": hidden_customer["version"], "state": "archived"})

    counts = {
        "asOf": "2026-01-01T12:00:00.000Z", "activeCustomerCount": 1, "activeProjectCount": 1,
        "workOrderCountsByState": {"draft": 1, "approved": 0, "in_progress": 0, "completed": 0, "closed": 0, "cancelled": 0},
        "taskCountsByState": {"to_do": 1, "in_progress": 0, "blocked": 0, "done": 0, "cancelled": 0},
        "overdueWorkOrderCount": 1,
    }
    require(dashboard(api, technician) == counts, "Dashboard counts only visible records under the active hierarchy")
    require(dashboard(api, admin) == counts | {
        "activeCustomerCount": 2, "activeProjectCount": 2,
        "workOrderCountsByState": counts["workOrderCountsByState"] | {"draft": 2},
        "taskCountsByState": counts["taskCountsByState"] | {"to_do": 2},
    }, "All-work visibility includes the empty active project and overdue uses the organisation's local date")
    reject(api, "getDashboard", admin, admin.path, "invalid_parameters", status=400, query="limit=1")
    reject(api, "getDashboard", admin, {"organisationId": "01"}, "invalid_parameters", status=400)


@case("dashboard.snapshot", ("getDashboard", "positive"))
def test_dashboard_overlaps_one_atomic_change(api, control, attempt, observer, evidence):
    admin = found(api, control)
    _, project = hierarchy(api, admin)
    order = create_order(api, admin, project, dueDate="2025-12-31")
    task = create_task(api, admin, order)
    before = dashboard(api, admin)
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction_gate(attempt.database, """
            LOCK TABLE tasks IN ACCESS EXCLUSIVE MODE;
            UPDATE work_orders SET state = 'cancelled', last_reason = 'Cancelled together' WHERE id = :'order';
            UPDATE tasks SET state = 'cancelled', last_reason = 'Cancelled together' WHERE id = :'task';
        """, commit=True, order=order["id"], task=task["id"]) as pid:
            pending = worker.submit(dashboard, api, admin)
            wait_for_waiter(lambda: blocked_transactions(observer, pid), pending)
        during = pending.result(timeout=8)
    after = dashboard(api, admin)
    require(before["overdueWorkOrderCount"] == before["workOrderCountsByState"]["draft"] == before["taskCountsByState"]["to_do"] == 1
            and after["workOrderCountsByState"]["cancelled"] == after["taskCountsByState"]["cancelled"] == 1
            and after["overdueWorkOrderCount"] == 0, "The committed change moves the order and task counts together")
    require(during in (before, after), "The overlapping dashboard describes one complete committed state")
    evidence["witnesses"].update(taskLockWait=True, coherentDashboard=True, nextReadSawCommit=True)
