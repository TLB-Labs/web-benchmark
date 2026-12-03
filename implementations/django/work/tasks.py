from django.utils.timezone import now

from benchmark.problems import Problem
from directory.services import check_version
from jobs.notifications import NotificationBatch

from .changes import (
    advance_work_order, change_record, check_budget, check_eligibility, create_record, lock_active_project,
    lock_memberships, membership_reference, public_values, record_change,
)
from .contribution_records import record_contribution, remove_attachment
from .models import OPEN_WORK_ORDER_STATES, UNFINISHED_TASK_STATES, Attachment, Comment, Task
from .queries import minor_value


ASSIGNMENT_FIELDS = {"assignee_membership_id", "scheduled_start", "scheduled_end"}
TASK_TRANSITIONS = {
    "start": (("to_do",), "in_progress", "started"),
    "block": (("in_progress",), "blocked", "blocked"),
    "unblock": (("blocked",), "in_progress", "unblocked"),
    "finish": (("in_progress",), "done", "finished"),
    "cancel": (UNFINISHED_TASK_STATES, "cancelled", "cancelled"),
}


def check_overlap(actor, assignee, start, end, *, except_id=None):
    if start is None:
        return
    overlapping = Task.objects.filter(
        organisation_id=actor.organisation_id, assignee_membership_id=assignee,
        state__in=UNFINISHED_TASK_STATES, scheduled_start__lt=end, scheduled_end__gt=start,
    )
    if except_id is not None:
        overlapping = overlapping.exclude(id=except_id)
    if overlapping.exists():
        raise Problem("schedule_overlap")


def create_task(actor, order, **values):
    assignee = values.get("assignee_membership_id")
    membership_reference(actor, assignee)
    project = lock_active_project(actor, order.project_id)
    if order.state not in OPEN_WORK_ORDER_STATES:
        raise Problem("lifecycle_conflict")
    if assignee is not None:
        member = lock_memberships(actor, assignee)[assignee]
        check_eligibility(member, "be_assigned_tasks")
    if order.approved_at is not None:
        check_budget(project, minor_value(values["estimated_minutes"], values["hourly_rate_minor"]))
    check_overlap(actor, assignee, values.get("scheduled_start"), values.get("scheduled_end"))
    at = now()
    task = create_record(actor, Task, at, work_order=order, **values)
    advance_work_order(order, at)
    batch = NotificationBatch(actor, at)
    batch.add("task_assigned", "task", task.id, [assignee], order, task)
    batch.enqueue()
    return task


def update_task(actor, task, *, version, **values):
    membership_reference(actor, values.get("assignee_membership_id"))
    check_version(task, version)
    order = task.work_order
    project = lock_active_project(actor, order.project_id)
    if order.state not in OPEN_WORK_ORDER_STATES or task.state not in UNFINISHED_TASK_STATES:
        raise Problem("lifecycle_conflict")
    if task.state != "to_do" and (
        values.keys() - ASSIGNMENT_FIELDS or ("assignee_membership_id" in values and values["assignee_membership_id"] is None)
    ):
        raise Problem("lifecycle_conflict")

    changes = {field: value for field, value in values.items() if getattr(task, field) != value}
    assignee = changes.get("assignee_membership_id", task.assignee_membership_id)
    previous_assignee = task.assignee_membership_id
    assignment_changed = bool(changes.keys() & ASSIGNMENT_FIELDS)
    if assignment_changed:
        members = lock_memberships(actor, task.assignee_membership_id, assignee)
        if assignee is not None and assignee != task.assignee_membership_id:
            check_eligibility(members[assignee], "be_assigned_tasks")
    if order.approved_at is not None and changes.keys() & {"estimated_minutes", "hourly_rate_minor"}:
        new_value = minor_value(
            changes.get("estimated_minutes", task.estimated_minutes),
            changes.get("hourly_rate_minor", task.hourly_rate_minor),
        )
        check_budget(project, new_value - minor_value(task.estimated_minutes, task.hourly_rate_minor))
    if assignment_changed:
        check_overlap(
            actor, assignee, changes.get("scheduled_start", task.scheduled_start),
            changes.get("scheduled_end", task.scheduled_end), except_id=task.id,
        )
    at = now()
    if change_record(actor, task, at, **changes):
        advance_work_order(order, at)
        if previous_assignee != assignee:
            batch = NotificationBatch(actor, at)
            batch.add("task_unassigned", "task", task.id, [previous_assignee], order, task)
            batch.add("task_assigned", "task", task.id, [assignee], order, task)
            batch.enqueue()


def delete_task(actor, task, version):
    check_version(task, version)
    order = task.work_order
    lock_active_project(actor, order.project_id)
    if order.state != "draft" or task.state != "to_do":
        raise Problem("lifecycle_conflict")
    lock_memberships(actor, task.assignee_membership_id)
    at = now()
    comments = Comment.objects.filter(organisation_id=actor.organisation_id, task_id=task.id)
    for comment in comments:
        record_contribution(actor, comment, task, "deleted", at)
    comments.delete()

    attachments = Attachment.objects.filter(organisation_id=actor.organisation_id, task_id=task.id)
    for attachment in attachments:
        remove_attachment(actor, attachment, task, at)

    record_change(actor, task, "deleted", at, before=public_values(task))
    task.delete()
    advance_work_order(order, at)


def transition_task(actor, task, *, version, action, reason=None, actual_minutes=None):
    check_version(task, version)
    order = task.work_order
    lock_active_project(actor, order.project_id)
    allowed_states, state, activity = TASK_TRANSITIONS[action]
    if (
        order.state not in OPEN_WORK_ORDER_STATES or task.state not in allowed_states
        or (order.state == "draft" and (action != "cancel" or task.state != "to_do"))
        or (action == "start" and task.assignee_membership_id is None)
    ):
        raise Problem("lifecycle_conflict")
    lock_memberships(actor, task.assignee_membership_id)
    at = now()
    change_record(
        actor, task, at, action=activity, state=state, actual_minutes=actual_minutes,
        last_reason=reason if reason is not None else task.last_reason,
    )
    if action == "start" and order.state == "approved":
        change_record(actor, order, at, action="started", state="in_progress")
    else:
        advance_work_order(order, at)
    if action == "block":
        batch = NotificationBatch(actor, at)
        batch.add("task_blocked", "task", task.id, [order.owner_membership_id], order, task)
        batch.enqueue()
