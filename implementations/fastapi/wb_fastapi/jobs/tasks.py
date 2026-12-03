from contextlib import contextmanager
import logging
from time import monotonic
from uuid import UUID

from celery.exceptions import Reject, Retry
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, select

from ..clock import utc_now
from ..db import engine
from ..directory.repository import organisation
from ..storage import delete_object
from .broker import ATTEMPT_SECONDS, FILE_DELETIONS, NOTIFICATIONS, REPORTS, app
from .models import JobAttempt, Report
from .notifications import write_batch
from .reports import publish, upload_csv


logger = logging.getLogger(__name__)
MAX_STARTS = 3
RETRY_SECONDS = 2


class AttemptDeadline:
    def __init__(self):
        self.ends_at = monotonic() + ATTEMPT_SECONDS

    def remaining(self):
        seconds = self.ends_at - monotonic()
        if seconds <= 0:
            raise TimeoutError("Job attempt expired")
        return seconds


@contextmanager
def transaction(deadline=None, *, snapshot=False):
    connection = engine()
    if snapshot:
        connection = connection.execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
    with Session(connection, expire_on_commit=False) as db, db.begin():
        if deadline is not None:
            milliseconds = max(1, int(deadline.remaining() * 1000))
            db.execute(text("SELECT set_config('transaction_timeout', :timeout, true)"),
                       {"timeout": str(milliseconds)})
        yield db
        if deadline is not None:
            deadline.remaining()


def locked_job(db, job_id):
    return db.exec(select(JobAttempt).where(JobAttempt.id == job_id).with_for_update()).one()


def locked_report(db, report_ref):
    if report_ref is None:
        return None
    organisation_id, report_id = report_ref
    # Keep terminal publication and its active-recipient check in the same
    # organisation lock order as API writes.
    organisation(db, organisation_id, lock=True)
    return db.exec(select(Report).where(
        Report.organisation_id == organisation_id, Report.id == report_id,
    ).with_for_update()).one()


def record_failure(db, job, report):
    now = utc_now()
    if report is not None:
        publish(db, report, job.id, now, failure_code="generation_failed")
    job.failed_at = now


def claim(job_id, queue, report_ref, deadline):
    with transaction(deadline) as db:
        db.execute(insert(JobAttempt).values(id=job_id, queue=queue, starts=0).on_conflict_do_nothing())
        job = locked_job(db, job_id)
        if job.failed_at is not None:
            return None
        report = locked_report(db, report_ref)
        if report is not None and report.finished_at is not None:
            return None
        starts = report.attempt_number if report is not None else job.starts
        if starts == MAX_STARTS:
            if job.finished_at is None:
                record_failure(db, job, report)
            return None
        job.starts = starts + 1
        if report is not None:
            report.attempt_number = job.starts
            report.state = "running"
            report.updated_at = utc_now()
        return job.starts, report


def needs_retry(job_id, number, report_ref):
    with transaction() as db:
        job = locked_job(db, job_id)
        if job.starts != number or job.finished_at is not None or job.failed_at is not None:
            return False
        if number < MAX_STARTS:
            return True
        record_failure(db, job, locked_report(db, report_ref))
        return False


def run_job(task, queue, effect, *, report_ref=None, prepare=None):
    deadline = AttemptDeadline()
    job_id = UUID(task.request.id)
    number = None
    try:
        claimed = claim(job_id, queue, report_ref, deadline)
        if claimed is None:
            return
        number, report = claimed
        result = prepare(report, deadline) if prepare is not None else None
        with transaction(deadline) as db:
            job = locked_job(db, job_id)
            if job.starts != number or job.failed_at is not None:
                return
            report = locked_report(db, report_ref)
            if report is not None and (report.attempt_number != number or report.finished_at is not None):
                return
            effect(db, job_id, report, result)
            if job.finished_at is None:
                job.finished_at = utc_now()
    except Exception as exc:
        logger.warning("Job attempt failed", extra={"error_type": type(exc).__name__})
        try:
            if number is None or needs_retry(job_id, number, report_ref):
                task.retry(countdown=RETRY_SECONDS)
        except Retry:
            raise
        except Exception:
            # Preserve the delivery if PostgreSQL cannot settle the failure
            # or the broker cannot accept our delayed retry.
            raise Reject(requeue=True) from None


@app.task(bind=True, name=f"wb_fastapi.{NOTIFICATIONS}", queue=NOTIFICATIONS, max_retries=None)
def deliver_notifications(self, organisation_id, actor_id, occurred_at, batch):
    def deliver(db, job_id, _report, _result):
        write_batch(db, job_id, organisation_id, actor_id, occurred_at, batch)

    run_job(self, NOTIFICATIONS, deliver)


@app.task(bind=True, name=f"wb_fastapi.{FILE_DELETIONS}", queue=FILE_DELETIONS, max_retries=None)
def delete_file(self, key):
    def remove(_report, deadline):
        deadline.remaining()
        delete_object(key, read_timeout=125)

    run_job(self, FILE_DELETIONS, lambda *_: None, prepare=remove)


@app.task(bind=True, name=f"wb_fastapi.{REPORTS}", queue=REPORTS, max_retries=None)
def generate_report(self, organisation_id, report_id):
    def prepare(report, deadline):
        return upload_csv(report, transaction(deadline, snapshot=True), deadline)

    def finish(db, job_id, report, key):
        publish(db, report, job_id, utc_now(), key=key, failure_code=None if key else "requester_ineligible")

    run_job(self, REPORTS, finish, report_ref=(organisation_id, report_id), prepare=prepare)
