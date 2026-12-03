from sqlalchemy import and_, func
from sqlmodel import Session, select

from ..directory.auth import Access
from . import repository as repo
from .models import ORDER_STATES, Project, Task, WorkOrder


# Group the whole numerator before applying PostgreSQL's integer division.
ESTIMATED_VALUE = (Task.estimated_minutes * Task.hourly_rate_minor + 30).self_group().op("/")(60)
ACTUAL_VALUE = (Task.actual_minutes * Task.hourly_rate_minor + 30).self_group().op("/")(60)
NOT_CANCELLED = Task.state != "cancelled"
DONE = Task.state == "done"


def task_value(minutes: int, hourly_rate: int) -> int:
    return (minutes * hourly_rate + 30) // 60


def progress(done: int, eligible: int) -> int:
    return 100 * done // eligible if eligible else 0


def estimated_sum(eligible):
    return func.coalesce(func.sum(ESTIMATED_VALUE).filter(eligible), 0)


def task_totals(eligible, done):
    return (
        estimated_sum(eligible),
        func.coalesce(func.sum(ACTUAL_VALUE).filter(DONE), 0),
        func.count().filter(eligible),
        func.count().filter(done),
    )


def order_totals(db: Session, order: WorkOrder) -> dict:
    estimated, actual, eligible, done = db.exec(
        select(*task_totals(NOT_CANCELLED, DONE)).where(*repo.order_tasks(order))
    ).one()
    return {
        "estimatedValueMinor": str(estimated),
        "actualValueMinor": str(actual),
        "progressPercent": progress(done, eligible),
    }


def project_orders(project: Project):
    return WorkOrder.organisation_id == project.organisation_id, WorkOrder.project_id == project.id


def committed_value(db: Session, project: Project) -> int:
    value = db.exec(
        select(estimated_sum(NOT_CANCELLED))
        .join(WorkOrder, and_(WorkOrder.id == Task.work_order_id, WorkOrder.organisation_id == Task.organisation_id))
        .where(*project_orders(project), WorkOrder.approved_at.is_not(None))
    ).one()
    return int(value)


def project_totals(db: Session, project: Project, access: Access) -> dict:
    filters = (*project_orders(project), repo.visible_orders(access))
    orders = select(WorkOrder.id, WorkOrder.organisation_id, WorkOrder.approved_at).where(*filters).subquery()
    approved = orders.c.approved_at.is_not(None)
    committed, actual, eligible, done = db.exec(
        select(*task_totals(and_(approved, NOT_CANCELLED), and_(approved, DONE)))
        .join(orders, and_(orders.c.id == Task.work_order_id, orders.c.organisation_id == Task.organisation_id))
    ).one()
    counts = dict(db.exec(
        select(WorkOrder.state, func.count()).where(*filters).group_by(WorkOrder.state)
    ).all())
    return {
        "committedMinor": str(committed),
        "actualValueMinor": str(actual),
        "remainingMinor": str(project.budget_minor - committed),
        "progressPercent": progress(done, eligible),
        "workOrderCountsByState": {state: counts.get(state, 0) for state in ORDER_STATES},
        "workScope": "all" if repo.has_all_work(access) else "visible",
    }
