from datetime import date, datetime

from benchmark.clock import instant
from benchmark.problems import Problem
from directory.activity import append_activity
from directory.models import Membership
from directory.queries import visible, with_grants
from directory.services import update_record

from .models import Customer, Project, Task, WorkOrder
from .queries import committed_value, visible_work_orders


ACTIVITY_FIELDS = {
    Customer: ("customer", {
        "name": "name", "contactName": "contact_name", "email": "email", "phone": "phone",
        "postalAddress": "postal_address", "notes": "notes", "state": "state",
    }),
    Project: ("project", {
        "name": "name", "description": "description", "customerId": "customer_id",
        "budgetMinor": "budget_minor", "state": "state",
    }),
    WorkOrder: ("work_order", {
        "number": "number", "projectId": "project_id", "title": "title", "description": "description",
        "priority": "priority", "dueDate": "due_date", "ownerId": "owner_membership_id",
        "state": "state", "lastReason": "last_reason", "closedAt": "closed_at",
    }),
    Task: ("task", {
        "workOrderId": "work_order_id", "title": "title", "description": "description",
        "position": "position", "estimatedMinutes": "estimated_minutes", "hourlyRateMinor": "hourly_rate_minor",
        "actualMinutes": "actual_minutes", "assigneeId": "assignee_membership_id",
        "scheduledStart": "scheduled_start", "scheduledEnd": "scheduled_end",
        "lastReason": "last_reason", "state": "state",
    }),
}


def public_values(record, fields=None):
    if fields is None:
        _, fields = ACTIVITY_FIELDS[type(record)]
    values = {}
    for name, field in fields.items():
        value = getattr(record, field)
        if value is not None:
            if name.endswith(("Id", "Minor")):
                value = str(value)
            elif isinstance(value, datetime):
                value = instant(value)
            elif isinstance(value, date):
                value = value.isoformat()
        values[name] = value
    return values


def record_change(actor, record, action, at, *, before=None, after=None):
    kind, _ = ACTIVITY_FIELDS[type(record)]
    ancestry = {}
    if isinstance(record, WorkOrder):
        ancestry = {"parent_type": "project", "parent_id": record.project_id, "work_order_id": record.id}
    elif isinstance(record, Task):
        ancestry = {
            "parent_type": "work_order", "parent_id": record.work_order_id, "work_order_id": record.work_order_id,
        }
    append_activity(actor, kind, record.id, action, at, before=before, after=after, **ancestry)


def create_record(actor, model, at, **values):
    record = model.objects.create(organisation_id=actor.organisation_id, created_at=at, updated_at=at, **values)
    record_change(actor, record, "created", at, after=public_values(record))
    return record


def change_record(actor, record, at, *, action="updated", **values):
    _, public_fields = ACTIVITY_FIELDS[type(record)]
    # Compare stored values before rendering instants to milliseconds.
    changed_fields = {
        name: field for name, field in public_fields.items()
        if field in values and getattr(record, field) != values[field]
    }
    before = public_values(record, changed_fields)
    changed = update_record(record, at, **values)
    if changed_fields:
        record_change(actor, record, action, at, before=before, after=public_values(record, changed_fields))
    return changed


def advance_work_order(order, at):
    order.version += 1
    order.updated_at = at
    order.save(update_fields=["version", "updated_at"])


def lock_work_order(actor, rows):
    order = visible(rows.select_for_update(of=("self",), no_key=True))
    # An assignment can change while the lock query waits on the order.
    if "see_all_work" not in actor.permission_names and order.owner_membership_id != actor.id:
        if not visible_work_orders(actor).filter(pk=order.id).exists():
            raise Problem("not_found")
    return order


def lock_project(actor, project_id):
    # Acquire the project before membership locks or checks of committed value.
    rows = Project.objects.filter(organisation_id=actor.organisation_id, id=project_id)
    return visible(rows.select_related("customer").select_for_update(of=("self",), no_key=True))


def lock_active_project(actor, project_id):
    project = lock_project(actor, project_id)
    if project.state == "archived" or project.customer.state == "archived":
        raise Problem("lifecycle_conflict")
    return project


def membership_reference(actor, membership_id):
    if membership_id is not None and not Membership.objects.filter(
        organisation_id=actor.organisation_id, id=membership_id,
    ).exists():
        raise Problem("not_found")


def lock_memberships(actor, *ids):
    rows = Membership.objects.filter(organisation_id=actor.organisation_id, id__in=set(ids) - {None})
    locked = with_grants(rows, "role_id").order_by("id").select_for_update(of=("self",), no_key=True)
    return {member.id: member for member in locked}


def check_eligibility(member, grant):
    if member.state != "active" or grant not in member.permission_names:
        raise Problem("assignment_ineligible")


def check_budget(project, increase):
    if committed_value(project) + increase > project.budget_minor:
        raise Problem("budget_exceeded")
