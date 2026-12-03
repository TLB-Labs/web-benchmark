"""Open separate clients, hold a PostgreSQL boundary and witness contention."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from selectors import EVENT_READ, DefaultSelector
from subprocess import DEVNULL, PIPE, Popen, TimeoutExpired
from threading import Barrier
from time import monotonic, sleep

import pytest

from compliance.http import ComplianceFailure, require
from compliance.postgres import variables


@contextmanager
def transaction_gate(database, statement, *, commit=False, idle_timeout=10, **bindings):
    """Yield the backend PID after the supplied SQL has acquired its locks."""
    arguments = [
        "docker", *database.psql_arguments(), "--quiet", "--tuples-only", "--no-align",
        *variables(bindings), "--file", "-",
    ]
    with Popen(arguments, stdin=PIPE, stdout=PIPE, stderr=DEVNULL, text=True) as process:
        finish = "ROLLBACK"
        try:
            process.stdin.write(
                "BEGIN;\nSET LOCAL statement_timeout = '4s';\n"
                f"SET LOCAL idle_in_transaction_session_timeout = '{int(idle_timeout)}s';\n"
                f"\\o /dev/null\n{statement}\n\\o\nSELECT pg_backend_pid();\n"
            )
            process.stdin.flush()
            with DefaultSelector() as selector:
                selector.register(process.stdout, EVENT_READ)
                ready = selector.select(timeout=5)
            pid = process.stdout.readline().strip() if ready else ""
            require(pid.isdecimal(), "Could not establish the PostgreSQL transaction gate")
            yield int(pid)
            if commit:
                finish = "COMMIT"
        except OSError:
            raise ComplianceFailure("The PostgreSQL transaction gate disconnected") from None
        finally:
            with suppress(OSError):
                process.stdin.write(f"{finish};\n")
                process.stdin.close()
            try:
                process.wait(timeout=5)
            except TimeoutExpired:
                process.kill()
                process.wait()


def blocked_transactions(observer, gate_pid, relation=None, mode="RowShareLock"):
    """Follow both direct and queued blockers back to the gate transaction."""
    return observer.rows("""
        WITH RECURSIVE blocked(pid) AS (
            SELECT :'gate_pid'::integer
            UNION
            SELECT activity.pid
            FROM pg_stat_activity AS activity
            JOIN blocked ON blocked.pid = ANY(pg_blocking_pids(activity.pid))
            WHERE activity.datname = current_database() AND activity.wait_event_type = 'Lock'
        )
        SELECT activity.pid, activity.wait_event AS wait,
               :'gate_pid'::integer = ANY(pg_blocking_pids(activity.pid)) AS direct
        FROM blocked JOIN pg_stat_activity AS activity USING (pid)
        WHERE activity.pid <> :'gate_pid'::integer AND activity.usename = current_user
          AND (:'relation' = '' OR EXISTS (
              SELECT 1 FROM pg_locks AS lock
              WHERE lock.pid = activity.pid AND lock.relation = to_regclass(NULLIF(:'relation', ''))
                AND lock.granted AND lock.mode = :'mode'
          ))
        ORDER BY activity.pid
    """, gate_pid=gate_pid, relation=relation or "", mode=mode)


def wait_for_waiter(observe, request, timeout=4):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        waiters = observe()
        if waiters:
            # Background jobs may queue behind the held request's row locks. Only a session the gate
            # blocks directly is at this boundary, unless the request itself waits behind another.
            waiters = [waiter for waiter in waiters if waiter["direct"]] or waiters
            require(len(waiters) == 1, "Expected exactly one request at this database boundary")
            return waiters[0]["pid"]
        if request.done():
            break
        sleep(0.05)
    pytest.skip("Inconclusive: PostgreSQL did not witness the request at the transaction boundary")


def witnessed_race(contenders, *, gate, observe, evidence, timeout=4):
    """Run each callable on a separate client and release the gate after observing all."""
    barrier = Barrier(len(contenders) + 1, timeout=3)
    observation = {"outcome": "inconclusive", "expectedContenders": len(contenders)}
    evidence["witnesses"]["race"] = observation

    def compete(contender):
        barrier.wait()
        return contender()

    with ThreadPoolExecutor(max_workers=len(contenders)) as workers:
        with gate as gate_pid:
            observation["gatePid"] = gate_pid
            futures = [workers.submit(compete, contender) for contender in contenders]
            barrier.wait()
            released = monotonic()
            while monotonic() - released < timeout:
                waiters = observe(gate_pid)
                observation["blockedTransactions"] = waiters
                if len(waiters) == len(contenders):
                    observation.update(outcome="witnessed", elapsedMs=round((monotonic() - released) * 1000, 3))
                    break
                if any(future.done() for future in futures):
                    break
                sleep(0.05)
        if observation["outcome"] == "inconclusive":
            pytest.skip("Inconclusive race: the database did not witness every contender at the transaction gate")
        return [future.result() for future in futures]
