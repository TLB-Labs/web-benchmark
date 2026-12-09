from sqlalchemy import BigInteger, any_, delete, literal
from sqlalchemy.dialects.postgresql import ARRAY
from sqlmodel import Session, select

from ..clock import utc_now
from ..directory.auth import Access
from ..directory.commands import append_activity, check_version, touch
from ..directory.repository import grants
from ..jobs.notifications import NotificationBatch, signers
from ..models import Membership
from ..problems import Problem
from . import repository as repo, resources, rollups
from .models import Attachment, Comment, Customer, FINAL_ORDERS, OPEN_ORDERS, Project, Task, UNFINISHED_TASKS, WorkOrder
from .schemas import FinishTask, RefuseSignOff, TaskWithReason, check_schedule


ASSIGNMENT_FIELDS = {"assignee_membership_id", "scheduled_start", "scheduled_end"}
ESTIMATE_FIELDS = {"estimated_minutes", "hourly_rate_minor"}
TASK_ACTIONS = {
    "start": (("to_do",), "in_progress", "started"),
    "block": (("in_progress",), "blocked", "blocked"),
    "unblock": (("blocked",), "in_progress", "unblocked"),
    "finish": (("in_progress",), "done", "finished"),
    "cancel": (UNFINISHED_TASKS, "cancelled", "cancelled"),
}


def fields(patch) -> dict:
    return patch.model_dump(exclude={"version"}, exclude_unset=True)


def effective_changes(record, proposed: dict) -> dict:
    return {field: value for field, value in proposed.items() if getattr(record, field) != value}


def require_active_project(project: Project) -> None:
    if project.state == "archived" or project.customer.state == "archived":
        raise Problem("lifecycle_conflict")


class WorkCommand:
    """Apply one command with one timestamp for its changes and activity records."""

    def __init__(self, db: Session, access: Access):
        self.db = db
        self.access = access
        self.now = utc_now()
        self.notifications = NotificationBatch()

    def commit(self) -> None:
        self.notifications.commit(self.db, self.access, self.now)

    def note(self, record, action: str, before: dict | None, after: dict | None) -> None:
        if isinstance(record, Task):
            record_type = "task"
            ancestry = dict(parent_type="work_order", parent_id=record.work_order_id, work_order_id=record.work_order_id)
        elif isinstance(record, WorkOrder):
            record_type = "work_order"
            ancestry = dict(parent_type="project", parent_id=record.project_id, work_order_id=record.id)
        elif isinstance(record, Project):
            record_type = "project"
            ancestry = {}
        else:
            record_type = "customer"
            ancestry = {}
        append_activity(self.db, self.access, self.now, record_type, record.id, action, before, after, **ancestry)

    def insert(self, model, values, activity_values):
        record = model(
            organisation_id=self.access.organisation_id, created_at=self.now, updated_at=self.now, **values,
        )
        self.db.add(record)
        self.db.flush()
        self.note(record, "created", None, activity_values(record))
        return record

    def change(self, record, changes: dict, activity_values, action="updated") -> None:
        if changes:
            before = activity_values(record)
            for field, value in changes.items():
                setattr(record, field, value)
            touch(record, self.now)
            self.note(record, action, before, activity_values(record))

    def lock_project(self, project_id: int) -> Project:
        project = repo.find(
            self.db, Project, project_id, Project.organisation_id == self.access.organisation_id,
            load=(repo.PROJECT_CUSTOMER,), lock=True,
        )
        require_active_project(project)
        return project

    def lock_memberships(self, *identifiers: int | None) -> dict[int, Membership]:
        ids = {identifier for identifier in identifiers if identifier is not None}
        if not ids:
            return {}
        member_ids = literal(list(ids), ARRAY(BigInteger))
        members = self.db.exec(
            select(Membership)
            .where(Membership.organisation_id == self.access.organisation_id, Membership.id == any_(member_ids))
            .order_by(Membership.id).with_for_update(key_share=True)
        )
        return {member.id: member for member in members}

    def require_eligible(self, member: Membership, permission: str) -> None:
        if member.state != "active" or permission not in grants(self.db, member.organisation_id, member.role_id):
            raise Problem("assignment_ineligible")

    def check_budget(self, project: Project, additional_value: int) -> None:
        if rollups.committed_value(self.db, project) + additional_value > project.budget_minor:
            raise Problem("budget_exceeded")


def update_customer(command: WorkCommand, customer: Customer, data) -> None:
    check_version(customer, data.version)
    state = data.state
    if state == customer.state:
        return
    if customer.state == "archived" and state != "active":
        raise Problem("lifecycle_conflict")
    if state == "archived" and command.db.exec(select(select(Project.id).where(
        Project.organisation_id == customer.organisation_id, Project.customer_id == customer.id,
        Project.state != "archived",
    ).exists())).one():
        raise Problem("lifecycle_conflict")
    action = {"archived": "archived", "active": "restored"}.get(state, "updated")
    command.change(customer, effective_changes(customer, fields(data)), resources.customer_values, action)


def create_project(command: WorkCommand, data) -> Project:
    customer = repo.customer(command.db, command.access, data.customer_id, lock=True)
    if customer.state == "archived":
        raise Problem("lifecycle_conflict")
    return command.insert(Project, data.model_dump(), resources.project_values)


def update_project(command: WorkCommand, project: Project, data) -> None:
    check_version(project, data.version)
    state = data.state
    if state == project.state:
        return
    customer = project.customer
    if project.state == "archived" and state == "active":
        customer = repo.find(command.db, Customer, customer.id, Customer.organisation_id == project.organisation_id,
                             lock=True)
    if customer.state == "archived" or (project.state == "archived" and state != "active"):
        raise Problem("lifecycle_conflict")
    if state == "archived" and command.db.exec(select(select(WorkOrder.id).where(
        *rollups.project_orders(project), WorkOrder.state.not_in(FINAL_ORDERS),
    ).exists())).one():
        raise Problem("lifecycle_conflict")
    budget = data.budget_minor
    if budget is not None and budget < project.budget_minor and budget < rollups.committed_value(command.db, project):
        raise Problem("budget_exceeded")
    action = {"archived": "archived", "active": "restored"}.get(state, "updated")
    command.change(project, effective_changes(project, fields(data)), resources.project_values, action)


def resolve_membership(command: WorkCommand, identifier: int | None) -> None:
    if identifier is None:
        return
    member_id = command.db.exec(select(Membership.id).where(
        Membership.id == identifier, Membership.organisation_id == command.access.organisation_id,
    )).one_or_none()
    if member_id is None:
        raise Problem("not_found")


def require_open(order: WorkOrder) -> None:
    if order.state not in OPEN_ORDERS:
        raise Problem("lifecycle_conflict")


def create_order(command: WorkCommand, data) -> WorkOrder:
    project = repo.project(command.db, command.access, data.project_id)
    resolve_membership(command, data.owner_membership_id)
    command.lock_project(project.id)
    members = command.lock_memberships(data.owner_membership_id)
    command.require_eligible(members[data.owner_membership_id], "own_work_orders")
    number = repo.next_number(command.db, command.access.organisation_id, command.now)
    return command.insert(WorkOrder, data.model_dump() | {"number": number}, resources.order_values)


def update_order(command: WorkCommand, order: WorkOrder, data) -> None:
    resolve_membership(command, data.owner_membership_id)
    check_version(order, data.version)
    command.lock_project(order.project_id)
    require_open(order)
    changes = effective_changes(order, fields(data))
    if "owner_membership_id" in changes:
        owner = data.owner_membership_id
        members = command.lock_memberships(order.owner_membership_id, owner)
        command.require_eligible(members[owner], "own_work_orders")
    command.change(order, changes, resources.order_values)
    if "owner_membership_id" in changes:
        command.notifications.add("work_order_owner_changed", [order.owner_membership_id], order)


def approve(command: WorkCommand, order: WorkOrder, project: Project) -> None:
    if order.state != "draft":
        raise Problem("lifecycle_conflict")
    value = command.db.exec(
        select(rollups.estimated_sum(rollups.NOT_CANCELLED)).where(*repo.order_tasks(order))
    ).one()
    if value <= 0:
        raise Problem("lifecycle_conflict")
    command.check_budget(project, int(value))
    command.change(order, {"state": "approved", "approved_at": order.approved_at or command.now},
                   resources.order_values, "approved")
    command.notifications.add("work_order_approved", [order.owner_membership_id], order)


def complete(command: WorkCommand, order: WorkOrder) -> None:
    if order.state != "in_progress":
        raise Problem("lifecycle_conflict")
    states = set(command.db.exec(select(Task.state).where(*repo.order_tasks(order)).distinct()))
    if "done" not in states or states.intersection(UNFINISHED_TASKS):
        raise Problem("lifecycle_conflict")
    command.change(order, {"state": "completed"}, resources.order_values, "completed")
    command.notifications.add("work_order_completed", signers(command.db, order.organisation_id), order)


def refuse_sign_off(command: WorkCommand, order: WorkOrder, tasks, reason: str) -> None:
    if order.state != "completed" or any(task.work_order_id != order.id or task.state != "done" for task in tasks):
        raise Problem("lifecycle_conflict")
    command.lock_memberships(*(task.assignee_membership_id for task in tasks))
    for task in tasks:
        command.change(task, {
            "state": "in_progress", "scheduled_start": None, "scheduled_end": None,
            "actual_minutes": None, "last_reason": reason,
        }, resources.task_values, "reopened")
        command.notifications.add("task_reopened", [task.assignee_membership_id], order, task=task)
    command.change(order, {"state": "in_progress", "last_reason": reason}, resources.order_values, "refused_sign_off")
    command.notifications.add("work_order_sign_off_refused", [order.owner_membership_id], order)


def cancel_order(command: WorkCommand, order: WorkOrder, reason: str) -> None:
    require_open(order)
    tasks = command.db.exec(
        select(Task).where(*repo.order_tasks(order), Task.state.in_(UNFINISHED_TASKS)).order_by(Task.id)
    ).all()
    command.lock_memberships(*(task.assignee_membership_id for task in tasks))
    changes = {"state": "cancelled", "last_reason": reason}
    for task in tasks:
        command.change(task, changes, resources.task_values, "cancelled")
    command.change(order, changes, resources.order_values, "cancelled")
    recipients = [order.owner_membership_id, *(task.assignee_membership_id for task in tasks)]
    command.notifications.add("work_order_cancelled", recipients, order)


def transition_order(command: WorkCommand, order: WorkOrder, data) -> None:
    selected = ()
    if isinstance(data, RefuseSignOff):
        task_ids = literal(data.task_ids, ARRAY(BigInteger))
        selected = command.db.exec(select(Task).where(
            Task.id == any_(task_ids), repo.visible_tasks(command.access),
        ).order_by(Task.id)).all()
        if len(selected) != len(data.task_ids):
            raise Problem("not_found")
    check_version(order, data.version)
    project = command.lock_project(order.project_id)
    match data.action:
        case "approve":
            approve(command, order, project)
        case "complete":
            complete(command, order)
        case "sign_off":
            if order.state != "completed":
                raise Problem("lifecycle_conflict")
            command.change(order, {"state": "closed", "closed_at": command.now}, resources.order_values, "signed_off")
            command.notifications.add("work_order_signed_off", [order.owner_membership_id], order)
        case "refuse_sign_off":
            refuse_sign_off(command, order, selected, data.reason)
        case "cancel":
            cancel_order(command, order, data.reason)


def check_overlap(command: WorkCommand, assignee_id, start, end, *, task_id=None) -> None:
    if start is None:
        return
    statement = select(Task.id).where(
        Task.organisation_id == command.access.organisation_id, Task.assignee_membership_id == assignee_id,
        Task.state.in_(UNFINISHED_TASKS), Task.scheduled_start < end, Task.scheduled_end > start,
    )
    if task_id is not None:
        statement = statement.where(Task.id != task_id)
    if command.db.exec(select(statement.exists())).one():
        raise Problem("schedule_overlap")


def create_task(command: WorkCommand, order: WorkOrder, data) -> Task:
    assignee = data.assignee_membership_id
    check_schedule(assignee, data.scheduled_start, data.scheduled_end)
    resolve_membership(command, assignee)
    project = command.lock_project(order.project_id)
    require_open(order)
    if assignee is not None:
        members = command.lock_memberships(assignee)
        command.require_eligible(members[assignee], "be_assigned_tasks")
    if order.approved_at is not None:
        command.check_budget(project, rollups.task_value(data.estimated_minutes, data.hourly_rate_minor))
    check_overlap(command, assignee, data.scheduled_start, data.scheduled_end)
    task = command.insert(Task, data.model_dump() | {"work_order_id": order.id}, resources.task_values)
    touch(order, command.now)
    command.notifications.add("task_assigned", [assignee], order, task=task)
    return task


def update_task(command: WorkCommand, order: WorkOrder, task: Task, data) -> None:
    proposed = fields(data)
    previous_assignee = task.assignee_membership_id
    assignee = proposed.get("assignee_membership_id", previous_assignee)
    start = proposed.get("scheduled_start", task.scheduled_start)
    end = proposed.get("scheduled_end", task.scheduled_end)
    check_schedule(assignee, start, end)
    resolve_membership(command, data.assignee_membership_id)
    check_version(task, data.version)
    project = command.lock_project(order.project_id)
    require_open(order)
    if task.state != "to_do" and (
        task.state not in ("in_progress", "blocked") or proposed.keys() - ASSIGNMENT_FIELDS or assignee is None
    ):
        raise Problem("lifecycle_conflict")

    changes = effective_changes(task, proposed)
    assignment_changed = bool(changes.keys() & ASSIGNMENT_FIELDS)
    if assignment_changed:
        members = command.lock_memberships(previous_assignee, assignee)
        if assignee is not None and assignee != previous_assignee:
            command.require_eligible(members[assignee], "be_assigned_tasks")
    if order.approved_at is not None and changes.keys() & ESTIMATE_FIELDS:
        old_value = rollups.task_value(task.estimated_minutes, task.hourly_rate_minor)
        new_value = rollups.task_value(
            changes.get("estimated_minutes", task.estimated_minutes),
            changes.get("hourly_rate_minor", task.hourly_rate_minor),
        )
        command.check_budget(project, new_value - old_value)
    if assignment_changed:
        check_overlap(command, assignee, start, end, task_id=task.id)
    if changes:
        command.change(task, changes, resources.task_values)
        touch(order, command.now)
    if "assignee_membership_id" in changes:
        command.notifications.add("task_unassigned", [previous_assignee], order, task=task)
        command.notifications.add("task_assigned", [assignee], order, task=task)


def transition_task(command: WorkCommand, order: WorkOrder, task: Task, data) -> None:
    check_version(task, data.version)
    command.lock_project(order.project_id)
    require_open(order)
    allowed, state, action = TASK_ACTIONS[data.action]
    if (
        task.state not in allowed
        or (data.action == "start" and task.assignee_membership_id is None)
        or (order.state == "draft" and (data.action != "cancel" or task.state != "to_do"))
    ):
        raise Problem("lifecycle_conflict")

    command.lock_memberships(task.assignee_membership_id)
    changes = {"state": state}
    if isinstance(data, TaskWithReason):
        changes["last_reason"] = data.reason
    if isinstance(data, FinishTask):
        changes["actual_minutes"] = data.actual_minutes
    command.change(task, changes, resources.task_values, action)
    if data.action == "block":
        command.notifications.add("task_blocked", [order.owner_membership_id], order, task=task)
    if data.action == "start" and order.state == "approved":
        command.change(order, {"state": "in_progress"}, resources.order_values, "started")
    else:
        touch(order, command.now)


def delete_task(command: WorkCommand, order: WorkOrder, task: Task, version: int) -> list[str]:
    check_version(task, version)
    command.lock_project(order.project_id)
    if order.state != "draft" or task.state != "to_do":
        raise Problem("lifecycle_conflict")
    command.lock_memberships(task.assignee_membership_id)

    db, access, now = command.db, command.access, command.now
    parent = {"type": "task", "id": str(task.id)}
    ancestry = dict(parent_type="task", parent_id=task.id, work_order_id=order.id)
    comments = db.exec(delete(Comment).where(
        Comment.organisation_id == task.organisation_id, Comment.task_id == task.id,
    ).returning(Comment.id, Comment.author_membership_id))
    for identifier, author_id in comments:
        append_activity(db, access, now, "comment", identifier, "deleted",
                        before={"parent": parent, "authorId": str(author_id)}, **ancestry)

    attachments = db.exec(delete(Attachment).where(
        Attachment.organisation_id == task.organisation_id, Attachment.task_id == task.id,
    ).returning(Attachment.id, Attachment.uploader_membership_id, Attachment.file_name,
                Attachment.media_type, Attachment.size_bytes, Attachment.object_key))
    keys = []
    for identifier, uploader_id, file_name, media_type, size, key in attachments:
        keys.append(key)
        append_activity(db, access, now, "attachment", identifier, "deleted", before={
            "parent": parent, "uploaderId": str(uploader_id),
            "fileName": file_name, "mediaType": media_type, "sizeBytes": size,
        }, **ancestry)

    command.note(task, "deleted", resources.task_values(task), None)
    db.delete(task)
    touch(order, now)
    return keys
