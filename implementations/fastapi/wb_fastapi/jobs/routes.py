import re
from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BeforeValidator, Field, model_validator
from pydantic_core import PydanticCustomError, ValidationError
from sqlalchemy import update
from sqlalchemy.orm import joinedload, selectinload
from sqlmodel import select

from ..clock import utc_now
from ..db import Database
from ..directory.auth import OrganisationAccess
from ..directory.commands import append_activity, lock_access
from ..directory.repository import page
from ..directory.resources import page_resource, record_fields
from ..directory.routes import ORGANISATION
from ..directory.schemas import Input
from ..models import Membership, User
from ..problems import FieldError, Problem
from ..storage import stream_object
from ..wire import Body, PAGE_PARAMETERS, Parameter, instant, path_id, query, query_choice
from ..work import repository as work
from ..work.resources import membership_reference
from ..work.routes import boolean
from ..work.schemas import Day, RecordId
from .broker import REPORTS, enqueue
from .models import Notification, REPORT_STATES, Report
from .reports import CSV_TYPE, criteria, report_values


router = APIRouter(prefix=ORGANISATION)
UUID_V4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
NOTIFICATION_ACTOR = joinedload(Notification.actor).joinedload(Membership.user).load_only(User.name)


def strict_bool(value):
    if not isinstance(value, bool):
        raise PydanticCustomError("bool_type", "Expected a Boolean.")
    return value


class MarkRead(Input):
    read: Annotated[Literal[True], BeforeValidator(strict_bool)]


class ReportCreate(Input):
    from_date: Day = Field(alias="fromDate")
    to_date: Day = Field(alias="toDate")
    project_id: RecordId | None = Field(default=None, alias="projectId")

    @model_validator(mode="after")
    def ordered_dates(self) -> Self:
        days = (self.to_date - self.from_date).days
        if not 0 <= days <= 365:
            code = "invalid_combination" if days < 0 else "out_of_range"
            raise ValidationError.from_exception_data(
                self.__class__.__name__,
                [{"type": PydanticCustomError(code, "Dates must be ordered and span at most 366 days."),
                  "loc": ("toDate",), "input": None}],
            )
        return self


def own_notifications(access):
    return (Notification.organisation_id == access.organisation_id,
            Notification.recipient_membership_id == access.membership_id)


def optional_instant(value):
    return instant(value) if value else None


def notification_resource(row):
    return record_fields(row) | {
        "actor": membership_reference(row.actor) if row.actor else {"type": "worker"},
        "occurredAt": instant(row.event_at), "readAt": optional_instant(row.read_at),
        "events": [{
            "type": event.event, "record": {"type": event.record_type, "id": str(event.record_id)},
            "workOrderNumber": event.work_order_number, "workOrderTitle": event.work_order_title,
            "taskTitle": event.task_title,
        } for event in row.events],
    }


@router.get("/notifications", operation_id="listNotifications")
def list_notifications(request: Request, db: Database, access: OrganisationAccess):
    parameters = query(request, **PAGE_PARAMETERS, read=Parameter(boolean))
    read = parameters.pop("read")
    filters = list(own_notifications(access))
    if read is not None:
        filters.append(Notification.read_at.is_not(None) if read else Notification.read_at.is_(None))
    items, total = page(db, Notification, filters, **parameters, load=(NOTIFICATION_ACTOR, selectinload(Notification.events)))
    return page_resource([notification_resource(row) for row in items], total, **parameters)


def mark_read(db, conditions):
    now = utc_now()
    db.execute(update(Notification).where(
        *conditions, Notification.read_at.is_(None),
    ).values(read_at=now, updated_at=now))
    db.commit()
    return Response(status_code=204)


@router.patch("/notifications", status_code=204, operation_id="markAllNotificationsRead")
def mark_all_notifications_read(request: Request, body: Body, db: Database, access: OrganisationAccess):
    query(request)
    body.validate(MarkRead)
    return mark_read(db, own_notifications(access))


@router.patch("/notifications/{notificationId}", status_code=204, operation_id="markNotificationRead")
def mark_notification_read(notificationId: str, request: Request, body: Body, db: Database, access: OrganisationAccess):
    identifier = path_id(notificationId, "notificationId")
    filters = (*own_notifications(access), Notification.id == identifier)
    if db.exec(select(Notification.id).where(*filters)).one_or_none() is None:
        raise Problem("not_found")
    query(request)
    body.validate(MarkRead)
    return mark_read(db, filters)


def own_reports(access):
    return (Report.organisation_id == access.organisation_id, Report.requester_membership_id == access.membership_id)


def report_resource(report: Report):
    return record_fields(report) | report_values(report) | {
        "finishedAt": optional_instant(report.finished_at), "failureCode": report.failure_code,
    }


def idempotency_key(request: Request) -> UUID:
    name = "Idempotency-Key"
    keys = request.headers.getlist(name)
    if len(keys) == 1 and UUID_V4.fullmatch(keys[0]):
        return UUID(keys[0])
    if not keys:
        code = "required"
    elif len(keys) > 1 or "," in keys[0]:
        code = "duplicate"
    else:
        code = "invalid_format"
    raise Problem("invalid_parameters", FieldError("header", name, code))


@router.get("/reports", operation_id="listReports")
def list_reports(request: Request, db: Database, access: OrganisationAccess):
    access.require("see_reports")
    parameters = query(request, **PAGE_PARAMETERS, state=Parameter(query_choice(*REPORT_STATES)))
    state = parameters.pop("state")
    filters = list(own_reports(access))
    if state is not None:
        filters.append(Report.state == state)
    reports, total = page(db, Report, filters, **parameters)
    return page_resource([report_resource(report) for report in reports], total, **parameters)


@router.post("/reports", status_code=202, operation_id="createReport")
def create_report(request: Request, response: Response, body: Body, db: Database, access: OrganisationAccess):
    organisation, access = lock_access(db, access, shared=True)
    access.require("see_reports")
    query(request)
    key = idempotency_key(request)
    data = body.validate(ReportCreate)
    if data.project_id is not None:
        work.project(db, access, data.project_id)
    db.exec(select(Membership.id).where(
        Membership.organisation_id == access.organisation_id, Membership.id == access.membership_id,
    ).with_for_update(key_share=True)).one()
    report = db.exec(select(Report).where(*own_reports(access), Report.idempotency_key == key)).one_or_none()
    is_new = report is None
    if is_new:
        now = utc_now()
        report = Report(
            organisation_id=organisation.id, requester_membership_id=access.membership_id, idempotency_key=key,
            time_zone=organisation.time_zone, created_at=now, updated_at=now, **data.model_dump(),
        )
        db.add(report)
        db.flush()
        append_activity(db, access, now, "report", report.id, "requested", after=report_values(report))
    else:
        if criteria(report) != (data.from_date, data.to_date, data.project_id):
            raise Problem("idempotency_key_conflict")
        response.status_code = 200
    detail = report_resource(report)
    response.headers["Location"] = f"/organisations/{organisation.id}/reports/{report.id}"
    if is_new:
        db.commit()
        enqueue(REPORTS, organisation.id, report.id)
    return detail


def visible_report(report_id: str, db: Database, access: OrganisationAccess):
    identifier = path_id(report_id, "reportId")
    if "see_reports" not in access.permissions:
        raise Problem("not_found")
    report = db.exec(select(Report).where(*own_reports(access), Report.id == identifier)).one_or_none()
    if report is None:
        raise Problem("not_found")
    return report


@router.get("/reports/{reportId}", operation_id="getReport")
def get_report(reportId: str, request: Request, db: Database, access: OrganisationAccess):
    report = visible_report(reportId, db, access)
    query(request)
    return report_resource(report)


@router.get("/reports/{reportId}/download", operation_id="downloadReport")
def download_report(reportId: str, request: Request, db: Database, access: OrganisationAccess):
    report = visible_report(reportId, db, access)
    query(request)
    if report.state != "ready":
        raise Problem("report_not_ready")
    return stream_object(report.object_key, CSV_TYPE, f'attachment; filename="report-{report.id}.csv"')
