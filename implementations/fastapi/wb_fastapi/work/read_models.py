from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import joinedload
from sqlmodel import select

from ..clock import business_now
from ..db import Database
from ..directory.auth import Access, OrganisationAccess
from ..directory.repository import id_order, organisation, page
from ..directory.resources import page_resource, record_fields
from ..directory.routes import ORGANISATION
from ..jobs.models import Report
from ..models import ActivityRecord, Membership, User
from ..problems import FieldError, Problem
from ..wire import PAGE_PARAMETERS, Parameter, instant, query, query_choice
from . import repository as repo
from .models import Customer, ORDER_STATES, Project, TASK_STATES, Task, WorkOrder
from .resources import membership_reference
from .routes import query_id


router = APIRouter(prefix=ORGANISATION)
DIRECTORY_TYPES = ("organisation", "membership", "role")
WORK_TYPES = ("customer", "project", "work_order", "task", "comment", "attachment")
ACTIVITY_TYPES = (*DIRECTORY_TYPES, *WORK_TYPES, "report")
ACTIVITY_ACTOR = joinedload(ActivityRecord.actor).joinedload(Membership.user).load_only(User.name)


def visible_activity(access: Access):
    record = ActivityRecord
    if "see_all_work" in access.permissions:
        visible = [record.record_type.in_((*DIRECTORY_TYPES, *WORK_TYPES))]
    else:
        projects = select(Project.id).where(repo.visible_projects(access))
        orders = select(WorkOrder.id).where(repo.visible_orders(access))
        customers = select(Customer.id).where(repo.visible_customers(access))
        visible = [
            record.record_type.in_(DIRECTORY_TYPES),
            and_(record.record_type == "customer", record.record_id.in_(customers)),
            and_(record.record_type == "project", record.record_id.in_(projects)),
            and_(record.record_type == "work_order", record.record_id.in_(orders)),
            and_(record.record_type == "attachment", record.parent_type == "project", record.parent_id.in_(projects)),
            and_(record.record_type.in_(("task", "comment", "attachment")), record.work_order_id.in_(orders)),
        ]
    if "see_reports" in access.permissions:
        visible.append(and_(record.record_type == "report", record.record_id.in_(
            select(Report.id).where(Report.organisation_id == access.organisation_id,
                                    Report.requester_membership_id == access.membership_id),
        )))
    return record.organisation_id == access.organisation_id, or_(*visible)


def activity_resource(record: ActivityRecord, show_email: bool):
    before, after = record.before_values, record.after_values
    if record.record_type == "membership" and not show_email:
        before, after = (
            {key: value for key, value in fields.items() if key != "email"} if fields is not None else None
            for fields in (before, after)
        )
    return record_fields(record) | {
        "actor": membership_reference(record.actor), "action": record.action,
        "record": {"type": record.record_type, "id": str(record.record_id)},
        "occurredAt": instant(record.occurred_at), "before": before, "after": after,
    }


@router.get("/activity-log", operation_id="listActivityRecords")
def list_activity(request: Request, db: Database, access: OrganisationAccess):
    access.require("see_activity_log")
    parameters = query(request, **PAGE_PARAMETERS, recordType=Parameter(query_choice(*ACTIVITY_TYPES)),
                       recordId=Parameter(query_id))
    kind, identifier = parameters.pop("recordType"), parameters.pop("recordId")
    filters = list(visible_activity(access))
    if kind is not None:
        filters.append(ActivityRecord.record_type == kind)
    if identifier is not None:
        if kind is None:
            raise Problem("invalid_parameters", FieldError("query", "recordId", "invalid_combination"))
        filters.append(ActivityRecord.record_id == identifier)
    records, total = page(
        db, ActivityRecord, filters, **parameters, load=(ACTIVITY_ACTOR,),
        order=(ActivityRecord.occurred_at.desc(), id_order(ActivityRecord)),
    )
    show_email = "manage_memberships" in access.permissions
    return page_resource([activity_resource(record, show_email) for record in records], total, **parameters)


@router.get("/dashboard", operation_id="getDashboard")
def dashboard(request: Request, db: Database, access: OrganisationAccess):
    query(request)
    observed = business_now()
    today = observed.astimezone(ZoneInfo(organisation(db, access.organisation_id).time_zone)).date()
    counts = db.exec(
        select(WorkOrder.state, func.count(), func.count().filter(repo.overdue(today)))
        .where(repo.visible_orders(access), repo.active_ancestors()).group_by(WorkOrder.state)
    ).all()
    orders = {state: count for state, count, _ in counts}
    tasks = dict(db.exec(
        select(Task.state, func.count())
        .join(WorkOrder, and_(WorkOrder.id == Task.work_order_id, WorkOrder.organisation_id == Task.organisation_id))
        .where(repo.visible_orders(access), repo.active_ancestors()).group_by(Task.state)
    ).all())
    customers = db.exec(
        select(func.count()).select_from(Customer).where(repo.visible_customers(access), Customer.state == "active")
    ).one()
    projects = db.exec(
        select(func.count()).select_from(Project).where(
            repo.visible_projects(access), Project.state == "active", Project.customer.has(Customer.state == "active"),
        )
    ).one()
    return {
        "asOf": instant(observed), "activeCustomerCount": customers, "activeProjectCount": projects,
        "workOrderCountsByState": {state: orders.get(state, 0) for state in ORDER_STATES},
        "taskCountsByState": {state: tasks.get(state, 0) for state in TASK_STATES},
        "overdueWorkOrderCount": sum(overdue for _, _, overdue in counts),
    }
