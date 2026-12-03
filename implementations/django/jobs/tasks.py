import logging
from contextlib import contextmanager
from time import monotonic

from celery.exceptions import Reject, Retry
from django.db import connection, transaction
from django.utils.timezone import now

from benchmark.celery import ATTEMPT_SECONDS, app
from benchmark.storage import delete_object
from directory.queries import lock_organisation

from .models import JobAttempt, Report
from .notifications import write_notifications
from .reports import build_report, publish


LOGGER = logging.getLogger(__name__)
MAX_STARTS = 3
RETRY_DELAY = 2


class AttemptTimedOut(Exception):
    pass


def check_deadline(deadline):
    if monotonic() >= deadline:
        raise AttemptTimedOut


@contextmanager
def bounded_transaction(deadline, *, snapshot=False):
    with transaction.atomic():
        check_deadline(deadline)
        with connection.cursor() as cursor:
            if snapshot:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            milliseconds = max(1, int((deadline - monotonic()) * 1000))
            cursor.execute("SELECT set_config('transaction_timeout', %s, true)", [str(milliseconds)])
        yield
        check_deadline(deadline)


def locked_report(reference):
    if reference is None:
        return None
    organisation_id, report_id = reference
    return Report.objects.select_for_update().get(organisation_id=organisation_id, pk=report_id)


def record_failure(job, report, at):
    if report is not None:
        publish(report, at, failure_code="generation_failed")
    job.failed_at = at
    job.save(update_fields=["failed_at"])


def claim(job_id, queue, report_ref, deadline):
    with bounded_transaction(deadline):
        job, _ = JobAttempt.objects.select_for_update().get_or_create(pk=job_id, defaults={"queue": queue})
        if job.failed_at is not None:
            return None
        # Report publication locks the organisation before the report so the
        # terminal notification sees a stable membership state.
        if report_ref is not None:
            lock_organisation(report_ref[0])
        report = locked_report(report_ref)
        if report is not None and report.finished_at is not None:
            return None
        starts = report.attempt_number if report is not None else job.starts
        at = now()
        if starts >= MAX_STARTS:
            if job.finished_at is None:
                record_failure(job, report, at)
            return None
        job.starts = starts + 1
        job.save(update_fields=["starts"])
        if report is not None:
            report.state = "running"
            report.attempt_number = job.starts
            report.updated_at = at
            report.save(update_fields=["state", "attempt_number", "updated_at"])
        return job.starts, report


def fail_attempt(job_id, number, report_ref):
    with transaction.atomic():
        job = JobAttempt.objects.select_for_update().get(pk=job_id)
        if job.starts != number or job.finished_at is not None or job.failed_at is not None:
            return False
        if number < MAX_STARTS:
            return True
        if report_ref is not None:
            lock_organisation(report_ref[0])
        record_failure(job, locked_report(report_ref), now())
        return False


def run_job(task, queue, effect, *, report_ref=None, prepare=None):
    deadline = monotonic() + ATTEMPT_SECONDS
    job_id = task.request.id
    number = None
    try:
        claimed = claim(job_id, queue, report_ref, deadline)
        if claimed is None:
            return
        number, report = claimed
        result = prepare(report, deadline) if prepare else None
        with bounded_transaction(deadline):
            job = JobAttempt.objects.select_for_update().get(pk=job_id)
            if job.starts != number or job.failed_at is not None:
                return
            if report_ref is not None:
                lock_organisation(report_ref[0])
                report = locked_report(report_ref)
                if report.attempt_number != number or report.finished_at is not None:
                    return
            at = now()
            effect(report, result, at)
            if job.finished_at is None:
                job.finished_at = now()
                job.save(update_fields=["finished_at"])
    except Exception as exc:
        LOGGER.warning("Job attempt failed", extra={"error_type": type(exc).__name__})
        # Publishing a retry can itself fail if Redis is unavailable. Preserve
        # the current delivery so it can be redelivered in that case.
        try:
            if number is None or fail_attempt(job_id, number, report_ref):
                task.retry(countdown=RETRY_DELAY)
        except Retry:
            raise
        except Exception as retry_error:
            raise Reject(requeue=True) from retry_error


@app.task(bind=True, queue="notifications", max_retries=None)
def deliver_notifications(self, organisation_id, actor_id, occurred_at, batch):
    def deliver(_report, _result, _at):
        write_notifications(self.request.id, organisation_id, actor_id, occurred_at, batch)

    run_job(self, "notifications", deliver)


@app.task(bind=True, queue="file-deletions", max_retries=None)
def delete_file(self, key):
    def remove(_report, _deadline):
        delete_object(key)

    run_job(self, "file-deletions", lambda *_: None, prepare=remove)


@app.task(bind=True, queue="reports", max_retries=None)
def generate_report(self, organisation_id, report_id):
    def prepare(report, deadline):
        return build_report(report, bounded_transaction(deadline, snapshot=True))

    def finish(report, key, at):
        publish(report, at, object_key=key, failure_code=None if key else "requester_ineligible")

    run_job(self, "reports", finish, report_ref=(organisation_id, report_id), prepare=prepare)
