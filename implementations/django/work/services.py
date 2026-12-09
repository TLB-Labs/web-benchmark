from django.db import connection
from django.utils.timezone import now

from benchmark.problems import Problem
from directory.queries import visible
from directory.services import check_version
from jobs.notifications import NotificationBatch, sign_off_recipients

from .changes import (
    change_record, check_budget, check_eligibility, create_record, lock_active_project, lock_memberships,
    lock_project, membership_reference,
)
from .models import FINAL_WORK_ORDER_STATES, OPEN_WORK_ORDER_STATES, UNFINISHED_TASK_STATES, Customer, Project, WorkOrder
from .queries import committed_value, estimated_total, order_tasks, visible_customers, visible_projects, visible_tasks


def create_customer(actor, **values):
    return create_record(actor, Customer, now(), **values)


def update_customer(actor, customer, *, version, **values):
    customer = visible(Customer.objects.select_for_update(no_key=True).filter(
        id=customer.id, organisation_id=actor.organisation_id,
    ))
    check_version(customer, version)
    state = values.get("state")
    if state == customer.state:
        return customer
    if customer.state == "archived" and state != "active":
        raise Problem("lifecycle_conflict")
    if state == "archived" and Project.objects.filter(
        organisation_id=actor.organisation_id, customer_id=customer.id,
    ).exclude(state="archived").exists():
        raise Problem("lifecycle_conflict")
    action = {"active": "restored", "archived": "archived"}.get(state, "updated")
    change_record(actor, customer, now(), action=action, **values)
    return customer


def create_project(actor, *, customer_id, **values):
    customer = visible(visible_customers(actor).filter(id=customer_id).select_for_update(of=("self",), no_key=True))
    if customer.state == "archived":
        raise Problem("lifecycle_conflict")
    return create_record(actor, Project, now(), customer=customer, **values)


def update_project(actor, project, *, version, **values):
    project = lock_project(actor, project.id)
    check_version(project, version)
    state = values.get("state")
    if state == project.state:
        return project
    if project.state == "archived" and state == "active":
        project.customer = visible(Customer.objects.select_for_update(no_key=True).filter(
            id=project.customer_id, organisation_id=actor.organisation_id,
        ))
    if project.customer.state == "archived" or (project.state == "archived" and state != "active"):
        raise Problem("lifecycle_conflict")
    if state == "archived" and WorkOrder.objects.filter(
        organisation_id=actor.organisation_id, project_id=project.id,
    ).exclude(state__in=FINAL_WORK_ORDER_STATES).exists():
        raise Problem("lifecycle_conflict")
    budget = values.get("budget_minor", project.budget_minor)
    if budget < project.budget_minor and budget < committed_value(project):
        raise Problem("budget_exceeded")
    action = {"active": "restored", "archived": "archived"}.get(state, "updated")
    change_record(actor, project, now(), action=action, **values)
    return project


def create_work_order(actor, *, project_id, owner_membership_id, **values):
    visible(visible_projects(actor).filter(id=project_id))
    membership_reference(actor, owner_membership_id)
    project = lock_active_project(actor, project_id)
    owner = lock_memberships(actor, owner_membership_id)[owner_membership_id]
    check_eligibility(owner, "own_work_orders")
    at = now()
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE work_order_counters SET last_number = last_number + 1, updated_at = %s
            WHERE organisation_id = %s RETURNING last_number
            """,
            (at, actor.organisation_id),
        )
        number, = cursor.fetchone()
    return create_record(actor, WorkOrder, at, project=project, owner_membership=owner, number=number, **values)


def update_work_order(actor, order, *, version, **values):
    owner = values.get("owner_membership_id", order.owner_membership_id)
    if "owner_membership_id" in values:
        membership_reference(actor, owner)
    check_version(order, version)
    lock_active_project(actor, order.project_id)
    if order.state not in OPEN_WORK_ORDER_STATES:
        raise Problem("lifecycle_conflict")
    owner_changed = owner != order.owner_membership_id
    if owner_changed:
        members = lock_memberships(actor, order.owner_membership_id, owner)
        check_eligibility(members[owner], "own_work_orders")
    at = now()
    change_record(actor, order, at, **values)
    if owner_changed:
        batch = NotificationBatch(actor, at)
        batch.add("work_order_owner_changed", "work_order", order.id, [owner], order)
        batch.enqueue()


def transition_work_order(actor, order, *, version, action, reason=None, task_ids=()):
    selected = list(visible_tasks(actor).filter(id__in=task_ids).order_by("id"))
    if len(selected) != len(task_ids):
        raise Problem("not_found")
    check_version(order, version)
    project = lock_active_project(actor, order.project_id)
    at = now()
    tasks = order_tasks(order)
    batch = NotificationBatch(actor, at)
    recipients = [order.owner_membership_id]

    match action:
        case "approve":
            if order.state != "draft":
                raise Problem("lifecycle_conflict")
            value = estimated_total(tasks)
            if value <= 0:
                raise Problem("lifecycle_conflict")
            check_budget(project, value)
            change_record(actor, order, at, action="approved", state="approved", approved_at=order.approved_at or at)
            event = "work_order_approved"
        case "complete":
            if (
                order.state != "in_progress" or tasks.filter(state__in=UNFINISHED_TASK_STATES).exists()
                or not tasks.filter(state="done").exists()
            ):
                raise Problem("lifecycle_conflict")
            change_record(actor, order, at, action="completed", state="completed")
            event = "work_order_completed"
            recipients = sign_off_recipients(actor.organisation_id)
        case "sign_off":
            if order.state != "completed":
                raise Problem("lifecycle_conflict")
            change_record(actor, order, at, action="signed_off", state="closed", closed_at=at)
            event = "work_order_signed_off"
        case "refuse_sign_off":
            if order.state != "completed" or any(task.work_order_id != order.id or task.state != "done" for task in selected):
                raise Problem("lifecycle_conflict")
            lock_memberships(actor, *(task.assignee_membership_id for task in selected))
            for task in selected:
                change_record(
                    actor, task, at, action="reopened", state="in_progress", last_reason=reason,
                    actual_minutes=None, scheduled_start=None, scheduled_end=None,
                )
                batch.add("task_reopened", "task", task.id, [task.assignee_membership_id], order, task)
            change_record(actor, order, at, action="refused_sign_off", state="in_progress", last_reason=reason)
            event = "work_order_sign_off_refused"
        case "cancel":
            if order.state not in OPEN_WORK_ORDER_STATES:
                raise Problem("lifecycle_conflict")
            unfinished = list(tasks.filter(state__in=UNFINISHED_TASK_STATES).order_by("id"))
            lock_memberships(actor, *(task.assignee_membership_id for task in unfinished))
            for task in unfinished:
                change_record(actor, task, at, action="cancelled", state="cancelled", last_reason=reason)
            change_record(actor, order, at, action="cancelled", state="cancelled", last_reason=reason)
            event = "work_order_cancelled"
            recipients.extend(task.assignee_membership_id for task in unfinished)
    batch.add(event, "work_order", order.id, recipients, order)
    batch.enqueue()
