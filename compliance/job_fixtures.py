from contextlib import contextmanager
from time import monotonic, sleep

import pytest

from compliance.concurrency import blocked_transactions, transaction_gate
from compliance.directory_fixtures import found, roles
from compliance.fault_diagnostics import fault_step
from compliance.http import ComplianceFailure, require
from compliance.test_work_lifecycle import member_as
from compliance.work_fixtures import create_order, create_task, hierarchy
from wb.runtime.host import CommandTimeout
from wb.runtime.worker_control import WorkerControl

RECOVERY_SECONDS = 180


def until(predicate, deadline, description, *, interval=0.1):
    while monotonic() < deadline:
        result = predicate()
        if result and monotonic() <= deadline:
            return result
        sleep(interval)
    raise ComplianceFailure(description)


def queue_delta(before, after):
    return {
        kind: {field: count - before[kind][field] for field, count in counts.items()}
        for kind, counts in after.items()
    }


def pending(counts):
    return sum(row[field] for row in counts.values() for field in ("queued", "running", "scheduled_retries"))


class ObservedWorkers:
    def __init__(self, group, witnesses):
        self.group = group
        self.witnesses = witnesses
        self.events = witnesses["workerEvents"] = []

    def inspect(self):
        with fault_step("Worker queue inspection"):
            return self.group.inspect_queue()

    def idle(self, timeout=10):
        def sample():
            try:
                counts = self.group.inspect_queue()
            except CommandTimeout:
                # As in settle(): one stalled read-only Docker invocation is
                # tolerated, but a later sample must still show idle queues.
                key = "idleInspectionTimeouts"
                self.witnesses[key] = self.witnesses.get(key, 0) + 1
                return None
            return counts if pending(counts) == 0 else None

        return until(sample, monotonic() + timeout, "Expected all queues to be idle", interval=0.35)

    def settle(self, predicate, deadline, description):
        def sample():
            try:
                counts = self.group.inspect_queue()
            except CommandTimeout:
                # One read-only Docker invocation can stall. Later samples
                # still have to witness settlement within the original deadline.
                key = "settlementInspectionTimeouts"
                self.witnesses[key] = self.witnesses.get(key, 0) + 1
                return None
            return counts if predicate(counts) else None

        with fault_step("Worker queue inspection during settlement"):
            return until(sample, deadline, description, interval=0.5)

    def stop(self, signal="SIGTERM", *, on_signaled=None):
        record = {"signal": signal, "stopRequestedAt": monotonic()}
        self.events.append(record)

        def stopping(started_at):
            record["startedAt"] = started_at

        def signaled():
            record["signalsSentAt"] = monotonic()
            if on_signaled is not None:
                on_signaled()

        with fault_step("Worker stop"):
            result = self.group.stop(signal, on_stopping=stopping, on_signaled=signaled)
        record.update(exitedAt=monotonic(), exits=result)
        require(len(result) == len(self.group.names) and all(not row["oom_killed"] for row in result.values()),
                "Every owned worker exited without an OOM kill")
        return record

    def replace(self, *, proxy_ports=None):
        record = {"replacementRequestedAt": monotonic()}
        self.events.append(record)
        with fault_step("Worker replacement"):
            ready = self.group.replace(proxy_ports=proxy_ports)
        record["readyAt"] = ready
        return min(ready.values())


@pytest.fixture
def workers(attempt, evidence):
    with fault_step("Worker control setup"):
        group = WorkerControl(attempt.runtime, attempt.active, attempt.entry)
    return ObservedWorkers(group, evidence["witnesses"])


@pytest.fixture
def notification_work(api, control):
    admin = found(api, control)
    role = roles(api, admin)["Technician"]
    technician = member_as(api, control, admin, role)
    _, project = hierarchy(api, admin)
    order = create_order(api, admin, project)

    return admin, technician, order


def assign(api, work, **fields):
    admin, technician, order = work
    return create_task(api, admin, order, assigneeId=technician.membership_id, **fields)


def notification_rows(observer, org):
    return observer.rows("""
        SELECT n.id::text, n.command_id::text, n.recipient_membership_id::text AS recipient,
               n.actor_membership_id::text AS actor, n.event_at::text,
               jsonb_agg(jsonb_build_object('type', e.event, 'record', e.record_id::text,
                   'position', e.position, 'orderTitle', e.work_order_title, 'taskTitle', e.task_title)
                   ORDER BY e.position) AS events
        FROM notifications n JOIN notification_events e
          ON e.organisation_id = n.organisation_id AND e.notification_id = n.id
        WHERE n.organisation_id = :'org'::bigint
        GROUP BY n.id ORDER BY n.id
    """, org=org)


@contextmanager
def notification_gate(control, org, *, abort_activity=None, sentinel_org=None):
    """Install a scoped, disposable dependency gate on a canonical write."""
    relation = "activity_records" if abort_activity else "notifications"
    operation = ("CREATE CONSTRAINT TRIGGER wb_compliance_gate AFTER INSERT ON activity_records "
                 "DEFERRABLE INITIALLY DEFERRED" if abort_activity else
                 "CREATE TRIGGER wb_compliance_gate BEFORE INSERT ON notifications")
    organisations = "(NEW.organisation_id = :'org'::bigint OR NEW.organisation_id = :'sentinel'::bigint)"
    condition = "AND NEW.record_type = :'record_type' AND NEW.action = :'action'" if abort_activity else ""
    record_type, action = abort_activity or ("", "")
    after_wait = ("RAISE EXCEPTION 'compliance transaction abort' USING ERRCODE = '23514';"
                  if abort_activity else "RETURN NEW;")
    control.execute(f"""
        BEGIN;
        CREATE FUNCTION wb_compliance_gate() RETURNS trigger
        LANGUAGE plpgsql AS $gate$
        BEGIN
            PERFORM pg_advisory_xact_lock(-NEW.organisation_id);
            {after_wait}
        END;
        $gate$;
        {operation}
        FOR EACH ROW WHEN ({organisations} {condition})
        EXECUTE FUNCTION wb_compliance_gate();
        COMMIT;
    """, org=org, sentinel=sentinel_org or org, record_type=record_type, action=action)
    try:
        yield
    finally:
        control.execute(f"""
            BEGIN;
            DROP TRIGGER wb_compliance_gate ON {relation};
            DROP FUNCTION wb_compliance_gate();
            COMMIT;
        """)


def hold_notification(attempt, org, *, seconds=190):
    return transaction_gate(
        attempt.database, "SELECT pg_advisory_xact_lock(-:'org'::bigint);",
        org=org, idle_timeout=seconds,
    )


def wait_for_attempt(observer, gate, deadline):
    def listen():
        rows = blocked_transactions(observer, gate, "notifications", "RowExclusiveLock")
        require(len(rows) <= 1, "The controlled job has more than one simultaneous handler")
        return rows[0] if rows else None

    with fault_step("Notification lock wait"):
        return until(listen, deadline, "The worker never reached the notification write boundary", interval=0.25)
