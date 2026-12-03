from concurrent.futures import ThreadPoolExecutor
from select import select
from time import monotonic, sleep

import pytest

from compliance.http import require
from compliance.test_work_records import create, founder


@pytest.mark.wb_case("work.projects.committed-snapshot", ("getProject", "positive"))
def test_project_rollups_stay_in_one_committed_snapshot(api, attempt, observer, founder, evidence):
    token, parent = founder
    customer = create(api, "createCustomer", token, parent, {"name": "Snapshot customer"})
    project = create(api, "createProject", token, parent, {
        "customerId": customer["id"], "name": "Snapshot project", "budgetMinor": "100",
    })
    target = parent | {"projectId": project["id"]}
    before, _ = api.operation("getProject", 200, token=token, path=target)
    organisation_id, project_id = int(parent["organisationId"]), int(project["id"])

    with ThreadPoolExecutor(max_workers=1) as requests, attempt.database.copy_session() as writer:
        # Block reads of work orders while project fields are available. Keep
        # the lock through a commit that changes the project and its roll-ups.
        writer.stdin.write(b"""
            BEGIN;
            SET LOCAL idle_in_transaction_session_timeout = '7s';
            LOCK TABLE work_orders IN ACCESS EXCLUSIVE MODE;
            SELECT pg_backend_pid();
        """)
        writer.stdin.flush()
        ready, _, _ = select([writer.stdout], [], [], 4)
        require(bool(ready), "Inconclusive: PostgreSQL did not acknowledge the work-order lock")
        pid = writer.stdout.readline().strip()
        require(pid.isdigit(), "Inconclusive: PostgreSQL did not return the locking backend")
        read = requests.submit(api.operation, "getProject", 200, token=token, path=target)

        waiting = []
        deadline = monotonic() + 4
        while monotonic() < deadline:
            waiting = observer.rows("""
                SELECT 1 FROM pg_locks
                WHERE relation = 'work_orders'::regclass AND NOT granted
                  AND :'blocker'::int = ANY(pg_blocking_pids(pid))
            """, blocker=pid.decode("ascii"))
            if waiting:
                break
            if read.done():
                break
            sleep(0.05)
        require(bool(waiting), "Inconclusive: no request was observed waiting on the work-order lock")

        writer.stdin.write(f"""
            UPDATE projects SET budget_minor = 200, version = version + 1, updated_at = now()
            WHERE organisation_id = {organisation_id} AND id = {project_id};
            WITH counter AS (
                UPDATE work_order_counters SET last_number = last_number + 1
                WHERE organisation_id = {organisation_id} RETURNING last_number
            ), owner AS (
                SELECT id FROM memberships WHERE organisation_id = {organisation_id}
            ), work AS (
                INSERT INTO work_orders (organisation_id, project_id, owner_membership_id, number, title, state,
                                         approved_at, closed_at)
                SELECT {organisation_id}, {project_id}, owner.id, last_number, 'Committed during read',
                       'closed', now(), now()
                FROM counter, owner RETURNING id, owner_membership_id
            )
            INSERT INTO tasks (organisation_id, work_order_id, assignee_membership_id, title, position, state,
                               estimated_minutes, actual_minutes, hourly_rate_minor)
            SELECT {organisation_id}, id, owner_membership_id, 'Finished task', 1, 'done', 60, 120, 40 FROM work;
            COMMIT;
        """.encode("ascii"))
        writer.stdin.flush()
        during, _ = read.result(timeout=8)

    after, _ = api.operation("getProject", 200, token=token, path=target)
    require(after["version"] == before["version"] + 1 and after["budgetMinor"] == "200"
            and after["committedMinor"] == "40" and after["actualValueMinor"] == "80"
            and after["workOrderCountsByState"]["closed"] == 1, "The next read observes the full committed change")
    require(during in (before, after), "The overlapping detail must match one committed project snapshot")
    evidence["witnesses"].update(workOrderLockWait=True, nextReadSawCommit=True, coherentSnapshot=True)
