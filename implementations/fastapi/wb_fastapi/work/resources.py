from datetime import date
from zoneinfo import ZoneInfo

from sqlalchemy.orm import joinedload
from sqlmodel import Session, select

from ..clock import business_now
from ..directory.auth import Access
from ..directory.resources import reference, versioned_fields
from ..models import Membership
from ..wire import instant
from . import repository as repo, rollups
from .models import Customer, OPEN_ORDERS, Project, Task, WorkOrder


def wire_id(identifier: int | None) -> str | None:
    return str(identifier) if identifier is not None else None


def customer_values(customer: Customer) -> dict:
    return {
        "name": customer.name,
        "state": customer.state,
        "contactName": customer.contact_name,
        "email": customer.email.lower() if customer.email is not None else None,
        "phone": customer.phone,
        "postalAddress": customer.postal_address,
        "notes": customer.notes,
    }


def customer_summary(customer: Customer) -> dict:
    return versioned_fields(customer) | {"name": customer.name, "state": customer.state}


def customer_detail(customer: Customer) -> dict:
    return versioned_fields(customer) | customer_values(customer)


def project_values(project: Project) -> dict:
    return {
        "name": project.name,
        "state": project.state,
        "description": project.description,
        "customerId": str(project.customer_id),
        "budgetMinor": str(project.budget_minor),
    }


def project_summary(project: Project) -> dict:
    return versioned_fields(project) | {
        "name": project.name,
        "state": project.state,
        "customer": reference(project.customer),
        "budgetMinor": str(project.budget_minor),
    }


def project_detail(db: Session, project: Project, access: Access) -> dict:
    return project_summary(project) | {"description": project.description} | rollups.project_totals(db, project, access)


def membership_reference(member: Membership) -> dict:
    return {"id": str(member.id), "name": member.user.name}


def local_today(time_zone: str) -> date:
    return business_now().astimezone(ZoneInfo(time_zone)).date()


def order_values(order: WorkOrder) -> dict:
    return {
        "projectId": str(order.project_id),
        "number": order.number,
        "ownerId": str(order.owner_membership_id),
        "title": order.title,
        "description": order.description,
        "priority": order.priority,
        "dueDate": order.due_date.isoformat() if order.due_date is not None else None,
        "state": order.state,
        "lastReason": order.last_reason,
        "closedAt": instant(order.closed_at) if order.closed_at is not None else None,
    }


def order_summary(order: WorkOrder, today: date) -> dict:
    return versioned_fields(order) | {
        "number": order.number,
        "title": order.title,
        "state": order.state,
        "priority": order.priority,
        "dueDate": order.due_date.isoformat() if order.due_date is not None else None,
        "overdue": order.due_date is not None and order.due_date < today and order.state in OPEN_ORDERS,
        "owner": membership_reference(order.owner),
        "project": reference(order.project),
    }


def order_detail(db: Session, order: WorkOrder, today: date) -> dict:
    db.exec(select(WorkOrder).where(
        WorkOrder.organisation_id == order.organisation_id, WorkOrder.id == order.id,
    ).options(joinedload(WorkOrder.project).options(repo.PROJECT_CUSTOMER), repo.ORDER_OWNER)).one()
    preview = db.exec(
        select(Task).where(*repo.order_tasks(order)).options(repo.TASK_ASSIGNEE)
        .order_by(*repo.TASK_ORDER).limit(10)
    ).all()
    result = order_summary(order, today)
    result["project"]["customer"] = reference(order.project.customer)
    return result | rollups.order_totals(db, order) | {
        "description": order.description,
        "lastReason": order.last_reason,
        "closedAt": instant(order.closed_at) if order.closed_at is not None else None,
        "taskPreview": [task_preview(task) for task in preview],
    }


def task_values(task: Task) -> dict:
    return {
        "title": task.title,
        "description": task.description,
        "position": task.position,
        "estimatedMinutes": task.estimated_minutes,
        "hourlyRateMinor": str(task.hourly_rate_minor),
        "actualMinutes": task.actual_minutes,
        "workOrderId": str(task.work_order_id),
        "assigneeId": wire_id(task.assignee_membership_id),
        "scheduledStart": instant(task.scheduled_start) if task.scheduled_start is not None else None,
        "scheduledEnd": instant(task.scheduled_end) if task.scheduled_end is not None else None,
        "lastReason": task.last_reason,
        "state": task.state,
    }


def task_preview(task: Task) -> dict:
    return {
        "id": str(task.id),
        "title": task.title,
        "state": task.state,
        "position": task.position,
        "assignee": membership_reference(task.assignee) if task.assignee is not None else None,
    }


def task_detail(task: Task) -> dict:
    fields = task_values(task)
    del fields["assigneeId"]
    actual = rollups.task_value(task.actual_minutes, task.hourly_rate_minor) if task.state == "done" else None
    return versioned_fields(task) | task_preview(task) | fields | {
        "actualValueMinor": str(actual) if actual is not None else None,
        "estimatedValueMinor": str(rollups.task_value(task.estimated_minutes, task.hourly_rate_minor)),
    }


def load_task_detail(db: Session, task: Task) -> dict:
    db.exec(select(Task).where(
        Task.organisation_id == task.organisation_id, Task.id == task.id,
    ).options(repo.TASK_ASSIGNEE)).one()
    return task_detail(task)
