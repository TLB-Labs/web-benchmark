from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
import json
from threading import Event
from time import monotonic, sleep
from urllib.parse import quote

import pytest

from compliance.concurrency import blocked_transactions, wait_for_waiter
from compliance.contribution_fixtures import upload_attachment
from compliance.directory_fixtures import found, roles
from compliance.http import require
from compliance.job_boundaries import postgres_commit_boundary, s3_delete_boundary
from compliance.job_fixtures import (
    RECOVERY_SECONDS, assign, hold_notification, notification_gate, notification_rows,
    pending, queue_delta, until, wait_for_attempt,
)
from compliance.test_attachments import object_store
from compliance.test_tracer import case, problem
from compliance.test_work_lifecycle import member_as
from compliance.work_fixtures import create_order, create_task, hierarchy, reject, task_path

def assigned_once(observer, org, task):
    rows = notification_rows(observer, org)
    if not rows:
        return None
    require(len(rows) == 1 and len(rows[0]["events"]) == 1
            and rows[0]["events"][0]["record"] == task["id"]
            and rows[0]["events"][0]["type"] == "task_assigned",
            "The command published exactly one assignment notification and event")
    return rows


def terminate_abandoned_connection(control, observer, gate, pid):
    waiting = blocked_transactions(observer, gate, "notifications", "RowExclusiveLock")
    if any(row["pid"] == pid for row in waiting):
        # Some servers detect a dead TCP client only when they next write to it.
        # The worker is already gone. Remove its orphaned server-side waiter
        # before observing new reservations at the same gate.
        require(control.execute("SELECT pg_terminate_backend(:'pid'::integer, 4000);", pid=pid) == "t",
                "The dead worker's PostgreSQL backend did not exit")


def terminal_delta(before, after):
    return sum(row["terminal_failures"] for row in queue_delta(before, after).values())


def checksum(rows):
    return sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@pytest.mark.wb_queue_fault
@case("jobs.fault.notification-commit-before-ack", ("listNotifications", "positive"))
def test_notification_commit_before_acknowledgement(api, attempt, control, observer, evidence, notification_work, workers):
    admin, _, _ = notification_work
    org = admin.path["organisationId"]
    before = workers.idle()
    proof = evidence["witnesses"]
    with postgres_commit_boundary() as (port, boundary), notification_gate(control, org):
        workers.stop()
        workers.replace(proxy_ports={"WB_DATABASE_URL": port})
        stopped = False
        try:
            with hold_notification(attempt, org) as gate:
                task = assign(api, notification_work)
                first = wait_for_attempt(observer, gate, monotonic() + 5)
                require(notification_rows(observer, org) == [], "Notification effects are invisible before commit")
                held_before = workers.inspect()
                require(pending(held_before) == 1, "A reservation exists before notification commit")
                boundary.target = first["pid"]
            observed_at = boundary.wait()
            committed = assigned_once(observer, org, task)
            require(committed is not None, "An independent connection did not see the notification commit")
            held = workers.inspect()
            separate_ack = pending(held) == 1
            atomic_ack = pending(held) == 0 and attempt.entry.data["queue"]["store"] == "postgresql"
            require(separate_ack or atomic_ack, "The job acknowledged outside the allowed commit boundary")
            proof.update(taskId=task["id"], commandId=committed[0]["command_id"], effectCommittedAt=observed_at,
                         acknowledgement="separate" if separate_ack else "atomic",
                         heldQueueDelta=queue_delta(before, held), beforeKillSha256=checksum(committed))
            workers.stop("SIGKILL")
            stopped = True
        finally:
            boundary.release.set()
            if not stopped:
                workers.stop()
                workers.replace()

        with hold_notification(attempt, org) as replay_gate:
            ready = workers.replace()
            if separate_ack:
                second = wait_for_attempt(observer, replay_gate, ready + RECOVERY_SECONDS)
                proof.update(replayBackendPid=second["pid"], replayObservedAt=monotonic())
                require(notification_rows(observer, org) == committed, "The replay cannot affect the committed batch")

    drained = workers.idle()
    observed = notification_rows(observer, org)
    require(observed == committed and drained == before, "Recovery changed the committed batch or failed to settle it")
    proof.update(replacementReadyAt=ready, drainedAt=monotonic(), afterRecoverySha256=checksum(observed),
                 recoveredQueueDelta=queue_delta(before, drained))


@pytest.mark.wb_queue_fault
@case("jobs.fault.file-deletion-retry", ("deleteAttachment", "positive"), ("listNotifications", "positive"))
def test_file_deletion_retries_after_the_object_is_gone(api, attempt, observer, evidence, notification_work, workers):
    admin, _, order = notification_work
    org = admin.path["organisationId"]
    data = b"Deletion fault fixture\n"
    attachment = upload_attachment(api, admin, {"type": "work_order", "id": order["id"]}, data)
    identifier = attachment["id"]
    target = admin.path | {"attachmentId": identifier}
    store = object_store(attempt)
    obj, = observer.rows("SELECT object_key FROM attachments WHERE organisation_id = :'org' AND id = :'id'",
                         org=org, id=identifier)
    key = obj["object_key"]
    object_path = f"/{store.bucket}/{key}"
    store.verify({"key": key, "sha256": sha256(data).hexdigest(), "sizeBytes": len(data), "mediaType": "text/plain"})
    before = workers.idle()
    proof = evidence["witnesses"]
    with s3_delete_boundary(quote(object_path, safe="/")) as (port, boundary):
        workers.stop()
        workers.replace(proxy_ports={"WB_S3_ENDPOINT": port})
        try:
            api.operation("deleteAttachment", 204, path=target, token=admin.token)
            held_at = boundary.wait()
            require(store.status("HEAD", object_path) == 404, "The held S3 reply follows durable object deletion")
            held = workers.inspect()
            require(pending(held) == 1, "The file deletion job has not acknowledged the held S3 success")
            workers.stop("SIGKILL")
            boundary.release.set()
            proof.update(attachmentId=identifier, originalSha256=sha256(data).hexdigest(), heldS3SuccessAt=held_at,
                         heldQueueDelta=queue_delta(before, held))

            ready = workers.replace(proxy_ports={"WB_S3_ENDPOINT": port})
            require(boundary.replayed.wait(max(0, ready + RECOVERY_SECONDS - monotonic())),
                    "A replacement never re-executed file deletion against the missing object")
            drained = workers.idle()
            proof.update(replacementReadyAt=ready, replayObservedAt=boundary.replayed_at, drainedAt=monotonic())
        finally:
            boundary.release.set()
            workers.stop()
            workers.replace()

    reject(api, "downloadAttachment", admin, target, "not_found", status=404)
    records = observer.rows("""
        SELECT action FROM activity_records WHERE organisation_id = :'org' AND record_type = 'attachment'
          AND record_id = :'id' ORDER BY id
    """, org=org, id=identifier)
    require(records == [{"action": "created"}, {"action": "deleted"}] and drained == before
            and store.status("HEAD", object_path) == 404,
            "Recovery must settle the missing object without repeating metadata removal or activity")
    proof.update(missingObjectStatus=404, recoveredQueueDelta=queue_delta(before, drained), deletionActivityCount=1)


@pytest.mark.wb_queue_fault
@case("jobs.fault.three-killed-starts-and-shutdown", ("listNotifications", "positive"))
def test_shutdown_recovery_and_attempt_budget(
    api, attempt, control, observer, evidence, notification_work, workers,
):
    admin, _, _ = notification_work
    org = admin.path["organisationId"]
    sentinel_admin = found(api, control)
    sentinel_recipient = member_as(api, control, sentinel_admin, roles(api, sentinel_admin)["Technician"])
    _, sentinel_project = hierarchy(api, sentinel_admin)
    sentinel_order = create_order(api, sentinel_admin, sentinel_project)
    sentinel_work = (sentinel_admin, sentinel_recipient, sentinel_order)
    sentinel_org = sentinel_admin.path["organisationId"]

    before = workers.idle()
    proof = evidence["witnesses"]
    proof.update(recoveryLimitSeconds=RECOVERY_SECONDS, stopLimitSeconds=30, expectedStartedAttempts=3, starts=[])
    with notification_gate(control, org, sentinel_org=sentinel_org), ExitStack() as gates:
        gate = gates.enter_context(hold_notification(attempt, org, seconds=750))
        first = assign(api, notification_work)
        observed = wait_for_attempt(observer, gate, monotonic() + 5)
        observed_at = monotonic()
        require(notification_rows(observer, org) == [], "No assignment effect committed before SIGTERM")
        term = Event()
        with (
            hold_notification(attempt, sentinel_org, seconds=45) as sentinel_gate,
            ThreadPoolExecutor(max_workers=1) as stopper,
        ):
            stopping = stopper.submit(workers.stop, on_signaled=term.set)
            require(term.wait(5), "Workers did not receive SIGTERM")
            sentinel = assign(api, sentinel_work)
            proof["sentinelTaskId"] = sentinel["id"]
            while not stopping.done():
                require(blocked_transactions(observer, sentinel_gate, "notifications", "RowExclusiveLock") == [],
                        "A worker reached the sentinel handler after SIGTERM")
                sleep(0.2)
            stopped = stopping.result()
            require(blocked_transactions(observer, sentinel_gate, "notifications", "RowExclusiveLock") == [],
                    "The sentinel reached its handler during shutdown")

        forced = any(result["forced"] for result in stopped["exits"].values())
        elapsed = stopped["exitedAt"] - stopped["startedAt"]
        require(elapsed <= 32 and (not forced or elapsed >= 30),
                "The shutdown exceeded its 30-second group kill deadline")
        require(notification_rows(observer, sentinel_org) == [],
                "The sentinel must remain unprocessed until worker replacement")
        proof.update(shutdownSeconds=round(elapsed, 3), forcedKill=forced,
                     shutdownBackendPid=observed["pid"], shutdownTaskId=first["id"],
                     sentinelAcceptedBeforeReplacement=False)
        terminate_abandoned_connection(control, observer, gate, observed["pid"])
        ready = workers.replace()
        until(lambda: assigned_once(observer, sentinel_org, sentinel), ready + 10,
              "The replacement did not process the queued sentinel")

        baseline_effect = []
        if forced:
            # A forced group stop consumed one killed start of the fault job.
            proof["starts"].append({"attempt": 1, "backendPid": observed["pid"], "observedAt": observed_at})
            deadline = ready + RECOVERY_SECONDS
        else:
            # Cooperative shutdown still needs a recovery witness. Start a
            # fresh command for the separate three-hard-kill attempt budget.
            recovered = wait_for_attempt(observer, gate, ready + RECOVERY_SECONDS)
            proof.update(shutdownReplayBackendPid=recovered["pid"], shutdownReplayObservedAt=monotonic())
            gates.close()
            baseline_effect = until(lambda: assigned_once(observer, org, first), monotonic() + 5,
                                    "The recovered shutdown job did not commit")
            require(workers.idle() == before, "The graceful shutdown job failed to settle")
            gate = gates.enter_context(hold_notification(attempt, org, seconds=750))
            first = assign(api, notification_work, position=2)
            ready = None
            deadline = monotonic() + 5

        proof["taskId"] = first["id"]
        for number in range(len(proof["starts"]) + 1, 4):
            observed = wait_for_attempt(observer, gate, deadline)
            now = monotonic()
            proof["starts"].append({
                "attempt": number, "backendPid": observed["pid"], "observedAt": now,
                "secondsFromReady": None if ready is None else round(now - ready, 3),
            })
            require(notification_rows(observer, org) == baseline_effect,
                    "No assignment effect committed before the worker kill")
            workers.stop("SIGKILL")
            terminate_abandoned_connection(control, observer, gate, observed["pid"])
            ready = workers.replace()
            deadline = ready + RECOVERY_SECONDS

        def terminal():
            counts = workers.inspect()
            delta = terminal_delta(before, counts)
            require(delta <= 1, "Expected at most one durable failure for the exhausted job")
            return counts if delta == 1 and pending(counts) == 0 else None

        settled = until(terminal, ready + RECOVERY_SECONDS, "Three killed starts did not produce a durable terminal failure",
                        interval=0.5)
        require(blocked_transactions(observer, gate, "notifications", "RowExclusiveLock") == []
                and notification_rows(observer, org) == baseline_effect,
                "An exhausted job reached the handler a fourth time or published an effect")
        workers.stop()
        workers.replace()
        require(workers.idle() == settled and blocked_transactions(observer, gate, "notifications", "RowExclusiveLock") == [],
                "The failed job did not remain durable after worker replacement")
        proof.update(queueDelta=queue_delta(before, settled), actualStartedAttempts=len(proof["starts"]),
                     terminalFailures=terminal_delta(before, settled), fourthExecution=False)


@pytest.mark.wb_queue_fault
@case("jobs.fault.healthy-and-timed-out-attempt", ("listNotifications", "positive"))
def test_healthy_and_timed_out_attempts(api, attempt, control, observer, evidence, notification_work, workers):
    admin, _, _ = notification_work
    org = admin.path["organisationId"]
    baseline = workers.idle()
    proof = evidence["witnesses"]
    proof.update(healthyHoldSeconds=118, expectedAttemptLimitSeconds=120)
    with notification_gate(control, org):
        with hold_notification(attempt, org) as gate:
            healthy = assign(api, notification_work)
            attempt_start = monotonic()
            first = wait_for_attempt(observer, gate, attempt_start + 5)
            started = monotonic()
            sleep(max(0, started + 118 - monotonic()))
            require(blocked_transactions(observer, gate, "notifications", "RowExclusiveLock") == [first]
                    and notification_rows(observer, org) == [],
                    "The same healthy attempt must reach the 118-second boundary without publishing early")
            proof.update(healthyTaskId=healthy["id"], healthyWaitSeconds=round(monotonic() - started, 3))
        until(lambda: assigned_once(observer, org, healthy), monotonic() + 5,
              "The attempt released near 120 seconds did not commit")
        require(workers.idle() == baseline, "The healthy attempt did not settle without a terminal failure")

        with hold_notification(attempt, org) as gate:
            timed = assign(api, notification_work, position=2)
            first = wait_for_attempt(observer, gate, monotonic() + 5)
            started = monotonic()
            proof.update(timedTaskId=timed["id"], timedBackendPid=first["pid"])

            lost = until(
                lambda: first not in blocked_transactions(observer, gate, "notifications", "RowExclusiveLock"),
                started + 133, "The timed attempt still controlled the publication boundary after its timeout",
                interval=0.25,
            )
            elapsed = monotonic() - started
            require(lost and elapsed >= 118 and len(notification_rows(observer, org)) == 1,
                    "The attempt must time out near its limit and leave no published effect")
            proof["timedOutAfterSeconds"] = round(elapsed, 3)

        def recovered():
            rows = notification_rows(observer, org)
            return rows if len(rows) == 2 else None

        rows = until(recovered, monotonic() + RECOVERY_SECONDS, "The timed-out job did not retry successfully")
        require([event["record"] for row in rows for event in row["events"]] == [healthy["id"], timed["id"]]
                and workers.idle() == baseline, "The timed-out job was published exactly once by the retry")
        proof.update(timedOutAttemptPublished=False, publishedEffects=len(rows), queueDelta=queue_delta(baseline, baseline))


@case("jobs.file-deletion.rollback-and-cascade", ("deleteTask", "positive"),
      ("deleteAttachment", "positive"), ("listNotifications", "positive"))
def test_file_deletion_rollback_and_cascade(api, attempt, control, observer, evidence, notification_work, workers):
    admin, _, order = notification_work
    task = create_task(api, admin, order)
    attachment = upload_attachment(api, admin, {"type": "task", "id": task["id"]})
    object_key, = observer.rows("SELECT object_key FROM attachments WHERE id = :'id'", id=attachment["id"])
    store = object_store(attempt)
    object_path = f"/{store.bucket}/{object_key['object_key']}"
    before = workers.idle()
    workers.stop()
    try:
        org = admin.path["organisationId"]
        path = admin.path | {"attachmentId": attachment["id"]}
        with notification_gate(control, org, abort_activity=("attachment", "deleted")):
            with ThreadPoolExecutor(max_workers=1) as pool, hold_notification(attempt, org, seconds=12) as gate:
                future = pool.submit(api.operation, "deleteAttachment", 500, path=path, token=admin.token)
                pid = wait_for_waiter(
                    lambda: blocked_transactions(observer, gate, "attachments", "RowExclusiveLock"), future,
                )
                require(workers.inspect() == before and store.status("HEAD", object_path) == 200,
                        "A witnessed pre-commit attachment deletion has no queue or object effect")
            body, _ = future.result(timeout=8)
            problem(body, "internal_error")
        require(workers.inspect() == before, "Rolling back attachment deletion preserves the queue baseline")
        api.operation("downloadAttachment", 200, path=path, token=admin.token)
        api.operation("deleteTask", 204, path=task_path(admin, task), token=admin.token,
                      query=f"version={task['version']}")
        reject(api, "downloadAttachment", admin, admin.path | {"attachmentId": attachment["id"]},
               "not_found", status=404)
        require(store.status("HEAD", object_path) == 200 and pending(workers.inspect()) == 1,
                "The cascade commits metadata deletion and queues the object for separate deletion")
    finally:
        ready = workers.replace()
    require(workers.idle() == before and store.status("HEAD", object_path) == 404,
            "The cascade deletion job removes the original object")
    evidence["witnesses"].update(rollbackBackendPid=pid, objectPresentAfterMetadataCommit=True,
                                 objectMissingAfterDrain=True, replacementReadyAt=ready)
