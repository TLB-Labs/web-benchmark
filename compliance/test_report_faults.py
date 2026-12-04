from contextlib import contextmanager
from time import monotonic, sleep
from urllib.parse import unquote

import pytest

from compliance.directory_fixtures import found, roles
from compliance.http import require
from compliance.job_boundaries import s3_write_boundary
from compliance.job_fixtures import RECOVERY_SECONDS, pending, queue_delta
from compliance.report_fixtures import (
    CSV_HEADER, csv_witness, download_report, get_report, ready_report, report_notifications, report_path, report_row,
    request_report, terminal_notification, verify_request_activity,
)
from compliance.test_attachments import object_store
from compliance.test_job_faults import terminal_delta
from compliance.test_tracer import case
from compliance.test_work_lifecycle import member_as
from compliance.work_fixtures import reject

ATTEMPT_SECONDS = 120


@pytest.fixture
def requester(api, control):
    admin = found(api, control)
    return member_as(api, control, admin, roles(api, admin)["Viewer"])


@contextmanager
def proxy_worker(workers):
    """Use the production worker with a loopback S3 response observer."""
    with s3_write_boundary() as (port, boundary):
        workers.stop()
        workers.replace(proxy_ports={"WB_S3_ENDPOINT": port})
        try:
            yield port, boundary
        finally:
            boundary.release.set()
            workers.stop()
            workers.replace()


def observe_unpublished(api, observer, workers, store, requester, report, boundary, attempt_number, *, seconds=10):
    held_at = boundary.wait(seconds)
    path = unquote(boundary.target)
    require(path.startswith(f"/{store.bucket}/") and store.status("HEAD", path) == 200,
            "The held S3 success must follow durable object creation")
    row = report_row(observer, requester, report)
    require(row["state"] == "running" and row["attempt_number"] == attempt_number and row["object_key"] is None
            and row["finished_at"] is None and not report_notifications(observer, requester, report),
            "The running attempt cannot publish state or a notification before receiving S3 success")
    running = get_report(api, requester, report)
    require(running["state"] == "running", "Polling shows the attempt is running at the publication boundary")
    reject(api, "downloadReport", requester, report_path(requester, report), "report_not_ready")
    require(pending(workers.inspect()) == 1, "The report job remains unacknowledged")
    return held_at, path.removeprefix(f"/{store.bucket}/")


@pytest.mark.wb_queue_fault
@pytest.mark.parametrize("fault", ["hard-kill", "timeout"], ids=["hard-kill", "timeout"])
@case("jobs.report.s3-success-before-publication", ("downloadReport", "positive"), ("getReport", "positive"))
def test_report_redelivery_never_publishes_abandoned_object(api, attempt, observer, evidence, requester, workers, fault):
    before = workers.idle()
    store = object_store(attempt)
    with proxy_worker(workers) as (port, boundary):
        report, _ = request_report(api, requester)
        held_at, abandoned = observe_unpublished(api, observer, workers, store, requester, report, boundary, 1)
        if fault == "hard-kill":
            workers.stop("SIGKILL")
            boundary.release.set()
            ready_at = workers.replace(proxy_ports={"WB_S3_ENDPOINT": port})
        else:
            sleep(max(0, held_at + ATTEMPT_SECONDS + 1 - monotonic()))
            row = report_row(observer, requester, report)
            require(row["object_key"] is None and not report_notifications(observer, requester, report),
                    "The timed-out attempt must leave no publication or notification")
            boundary.release.set()
            ready_at = monotonic()

        ready = ready_report(api, requester, report, ready_at + RECOVERY_SECONDS)
        row = report_row(observer, requester, ready)
        require(boundary.replayed.is_set(), "The replacement wrote a new object before publication")
        written = unquote(boundary.replayed_target).removeprefix(f"/{store.bucket}/")
        require(row["state"] == "ready" and row["attempt_number"] == 2 and row["object_key"] == written != abandoned,
                "Only the fresh key written by the second attempt is published")
        terminal_notification(observer, requester, ready, row, "report_ready")
        verify_request_activity(observer, requester, report)
        data = download_report(api, requester, ready)
        require(data == CSV_HEADER and workers.idle() == before, "The recovered report has one empty CSV and settles")
        evidence["witnesses"].update(reportId=report["id"], heldS3SuccessAt=held_at, recoveryAnchorAt=ready_at,
                                     publishedAt=monotonic(), publishedAttempt=row["attempt_number"],
                                     abandonedAttemptPublished=False, recovered=csv_witness(data))


@pytest.mark.wb_queue_fault
@case("jobs.report.healthy-near-attempt-limit", ("getReport", "positive"), ("downloadReport", "positive"))
def test_healthy_report_attempt_near_limit(api, attempt, observer, evidence, requester, workers):
    before = workers.idle()
    with proxy_worker(workers) as (_, boundary):
        started = monotonic()
        report, _ = request_report(api, requester)
        held_at, saved = observe_unpublished(api, observer, workers, object_store(attempt), requester, report, boundary, 1)
        # Anchor to the request start so S3 and observation latency are inside the 118 seconds.
        released_at = started + 118
        sleep(max(0, released_at - monotonic()))
        require(not report_notifications(observer, requester, report), "The held healthy attempt has no terminal effect")
        boundary.release.set()
        ready = ready_report(api, requester, report, monotonic() + 5)
        row = report_row(observer, requester, ready)
        require(row["object_key"] == saved and row["attempt_number"] == 1 and workers.idle() == before,
                "The first healthy attempt remains valid near its deadline and publishes its own key")
        terminal_notification(observer, requester, ready, row, "report_ready")
        evidence["witnesses"].update(reportId=report["id"], heldS3SuccessAt=held_at, releaseAt=released_at,
                                     readyAt=monotonic(), expectedAttemptLimitSeconds=ATTEMPT_SECONDS)


@pytest.mark.wb_queue_fault
@case("jobs.report.three-killed-starts", ("getReport", "positive"), ("downloadReport", "validation"))
def test_report_attempt_budget_survives_three_kills(api, attempt, observer, evidence, requester, workers):
    before = workers.idle()
    store = object_store(attempt)
    proof = evidence["witnesses"]
    starts = proof["starts"] = []
    report = None
    workers.stop()
    try:
        for number in range(1, 4):
            # Install the next observer before any replacement can accept the
            # reserved report, even if its lease expired during the kill.
            with s3_write_boundary() as (port, boundary):
                ready_at = workers.replace(proxy_ports={"WB_S3_ENDPOINT": port})
                proof.update(waitingForAttempt=number, replacementReadyAt=ready_at)
                if report is None:
                    report, _ = request_report(api, requester)
                    proof["reportId"] = report["id"]
                held_at, key = observe_unpublished(
                    api, observer, workers, store, requester, report, boundary, number,
                    seconds=max(1, ready_at + RECOVERY_SECONDS - monotonic()),
                )
                starts.append({"attempt": number, "workerReadyAt": ready_at, "heldS3SuccessAt": held_at,
                               "keySha256": csv_witness(key.encode())["sha256"]})
                del proof["waitingForAttempt"]
                workers.stop("SIGKILL")
                boundary.release.set()

                if number == 3:
                    workers.replace(proxy_ports={"WB_S3_ENDPOINT": port})
                    after = workers.idle(RECOVERY_SECONDS)
                    require(not boundary.replayed.is_set(), "Attempt exhaustion forbids a fourth S3 write")
    finally:
        workers.stop()
        workers.replace()

    row = report_row(observer, requester, report)
    require(get_report(api, requester, report)["failureCode"] == "generation_failed"
            and row["attempt_number"] == 3 and row["state"] == "failed" and row["object_key"] is None
            and terminal_delta(before, after) == 1 and pending(after) == 0,
            "Three killed starts settle one durable failure without publishing")
    require(len({start["keySha256"] for start in starts}) == 3, "Every started attempt used a fresh S3 key")
    terminal_notification(observer, requester, report, row, "report_failed")
    verify_request_activity(observer, requester, report)
    reject(api, "downloadReport", requester, report_path(requester, report), "report_not_ready")
    proof.update(failedAt=monotonic(), fourthExecution=False, queueDelta=queue_delta(before, after))
