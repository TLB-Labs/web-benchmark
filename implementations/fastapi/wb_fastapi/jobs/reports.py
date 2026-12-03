import csv
from datetime import UTC, date, datetime, time, timedelta
from tempfile import TemporaryFile
from uuid import UUID, uuid4

from sqlalchemy import Date, cast, func
from sqlalchemy.orm import aliased
from sqlmodel import Session, select

from ..directory.auth import Access
from ..directory.repository import grants, organisation
from ..models import Membership, User
from ..storage import put_object
from ..work import repository as work
from ..work.models import Customer, Project, Task, WorkOrder
from ..work.rollups import task_value
from .models import Notification, NotificationEvent, Report


CSV_HEADER = (
    "customer_name", "project_name", "work_order_number", "work_order_title", "work_order_closed_date",
    "task_title", "task_position", "assignee_name", "estimated_minutes", "actual_minutes",
    "estimated_value_minor", "actual_value_minor", "currency",
)
CSV_TYPE = "text/csv; charset=utf-8"
FETCH_ROWS = 512


def requester(db: Session, report: Report, *, require_grant: bool) -> Access | None:
    member = db.exec(select(Membership).where(
        Membership.organisation_id == report.organisation_id,
        Membership.id == report.requester_membership_id,
        Membership.state == "active",
    )).one_or_none()
    if member is None:
        return None
    permissions = frozenset(grants(db, member.organisation_id, member.role_id)) if require_grant else frozenset()
    if require_grant and "see_reports" not in permissions:
        return None
    return Access(member.organisation_id, member.user_id, member.id, permissions)


def formula_safe(value: str | None) -> str:
    if value and value[0] in "=+-@\t\r":
        return "'" + value
    return value or ""


def report_rows(db: Session, report: Report, access: Access):
    # Comparing local dates handles repeated or skipped midnights as well as DST.
    local_date = cast(func.timezone(report.time_zone, WorkOrder.closed_at), Date)
    assignee = aliased(Membership)
    statement = (
        select(Customer.name, Project.name, WorkOrder.number, WorkOrder.title, local_date,
               Task.title, Task.position, User.name, Task.estimated_minutes, Task.actual_minutes, Task.hourly_rate_minor)
        .select_from(WorkOrder)
        .join(Project, WorkOrder.project)
        .join(Customer, Project.customer)
        .join(Task, (Task.organisation_id == WorkOrder.organisation_id) & (Task.work_order_id == WorkOrder.id))
        .outerjoin(assignee, (assignee.organisation_id == Task.organisation_id) & (assignee.id == Task.assignee_membership_id))
        .outerjoin(User, User.id == assignee.user_id)
        .where(work.visible_orders(access), WorkOrder.state == "closed", local_date.between(report.from_date, report.to_date),
               Task.state == "done")
        .order_by(WorkOrder.number, *work.TASK_ORDER)
        .execution_options(yield_per=FETCH_ROWS)
    )
    # The wider UTC predicates allow the canonical closed-time index to
    # narrow the scan without assuming a particular offset for either day.
    if report.from_date > date.min:
        start = datetime.combine(report.from_date - timedelta(days=1), time.min, UTC)
        statement = statement.where(WorkOrder.closed_at >= start)
    if report.to_date < date.max - timedelta(days=1):
        end = datetime.combine(report.to_date + timedelta(days=2), time.min, UTC)
        statement = statement.where(WorkOrder.closed_at < end)
    if report.project_id is not None:
        statement = statement.where(WorkOrder.project_id == report.project_id)
    return db.exec(statement)


def generate_csv(db: Session, report: Report, spool):
    access = requester(db, report, require_grant=True)
    if access is None:
        return False
    currency = organisation(db, report.organisation_id).currency
    csv_out = csv.writer(spool, lineterminator="\r\n")
    csv_out.writerow(CSV_HEADER)
    rows = report_rows(db, report, access)
    try:
        for customer, project, order, order_title, day, task, position, assignee, estimated, actual, rate in rows:
            csv_out.writerow((
                formula_safe(customer), formula_safe(project), order, formula_safe(order_title), day.isoformat(),
                formula_safe(task), position, formula_safe(assignee), estimated, actual,
                task_value(estimated, rate), task_value(actual, rate), currency,
            ))
    finally:
        rows.close()
    return True


def upload_csv(report, snapshot, deadline):
    with TemporaryFile(mode="w+", encoding="utf-8", newline="") as spool:
        with snapshot as db:
            if not generate_csv(db, report, spool):
                return None
        spool.flush()
        size = spool.buffer.tell()
        spool.buffer.seek(0)
        key = f"reports/{report.organisation_id}/{report.id}/{uuid4()}.csv"
        deadline.remaining()
        put_object(key, spool.buffer, size, CSV_TYPE, read_timeout=125)
        return key


def publish(db: Session, report: Report, command_id: UUID, now, *, key=None, failure_code=None):
    report.state = "ready" if key else "failed"
    report.object_key = key
    report.failure_code = failure_code
    report.finished_at = report.updated_at = now
    if requester(db, report, require_grant=False) is not None:
        notification = Notification(
            organisation_id=report.organisation_id, command_id=command_id,
            recipient_membership_id=report.requester_membership_id, actor_type="worker", report_id=report.id,
            event_at=now, created_at=now, updated_at=now,
        )
        db.add(notification)
        db.flush()
        db.add(NotificationEvent(
            organisation_id=report.organisation_id, notification_id=notification.id, position=1,
            event=f"report_{report.state}", record_type="report", record_id=report.id, created_at=now, updated_at=now,
        ))


def criteria(report: Report) -> tuple[date, date, int | None]:
    return report.from_date, report.to_date, report.project_id


def report_values(report: Report):
    return {
        "requesterId": str(report.requester_membership_id),
        "projectId": str(report.project_id) if report.project_id is not None else None,
        "fromDate": report.from_date.isoformat(), "toDate": report.to_date.isoformat(),
        "timeZone": report.time_zone, "state": report.state,
    }
