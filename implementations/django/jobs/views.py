import re

from django.db.models import Prefetch
from django.db.models.functions import Now
from django.utils.timezone import now
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from benchmark.problems import Problem, violation
from benchmark.storage import stream_object
from benchmark.wire import StrictSerializer, body, path_id, query, query_choice
from directory.activity import append_activity
from directory.models import Membership
from directory.permissions import OrganisationAccess, require_grant
from directory.queries import visible
from directory.serializers import IdField, RecordRepresentation, UTCInstantField, invalid
from directory.views import OrganisationView, WorkWriteView
from work.queries import CREATION_ORDER, page, page_parameters, visible_projects
from work.serializers import CalendarDateField

from .models import REPORT_STATES, Notification, NotificationEvent, Report
from .reports import CSV_MEDIA_TYPE
from .tasks import generate_report


UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


def report_key(request):
    value = request.headers.get("Idempotency-Key")
    if value is None:
        code = "required"
    elif "," in value:
        code = "duplicate"
    elif not UUID4.fullmatch(value):
        code = "invalid_format"
    else:
        return value
    raise Problem("invalid_parameters", [violation("header", "Idempotency-Key", code)])


class ReportCreate(StrictSerializer):
    fromDate = CalendarDateField(source="from_date")
    toDate = CalendarDateField(source="to_date")
    projectId = IdField(source="project_id", required=False, allow_null=True, default=None)

    def validate(self, attrs):
        span = (attrs["to_date"] - attrs["from_date"]).days
        if span < 0:
            raise serializers.ValidationError({"toDate": serializers.ErrorDetail(
                "The last date must follow the first.", code="invalid_combination",
            )})
        if span > 365:
            raise serializers.ValidationError({"toDate": serializers.ErrorDetail(
                "The range can contain at most 366 days.", code="out_of_range",
            )})
        return attrs


class ReportRepresentation(RecordRepresentation):
    requesterId = serializers.CharField(source="requester_membership_id")
    projectId = serializers.CharField(source="project_id", allow_null=True)
    fromDate = serializers.DateField(source="from_date")
    toDate = serializers.DateField(source="to_date")
    timeZone = serializers.CharField(source="time_zone")
    state = serializers.CharField()
    finishedAt = UTCInstantField(source="finished_at", allow_null=True)
    failureCode = serializers.CharField(source="failure_code", allow_null=True)


def requester_reports(actor):
    return Report.objects.filter(organisation_id=actor.organisation_id, requester_membership_id=actor.id)


class Reports(WorkWriteView):
    write_grant = "see_reports"

    def get(self, request, **kwargs):
        require_grant(self.actor, "see_reports")
        params = page_parameters(request, state=query_choice(REPORT_STATES))
        rows = requester_reports(self.actor)
        if params["state"] is not None:
            rows = rows.filter(state=params["state"])
        return Response(page(rows.order_by(*CREATION_ORDER), params, ReportRepresentation))

    def post(self, request, **kwargs):
        query(request)
        key = report_key(request)
        criteria = body(request, ReportCreate)
        if criteria["project_id"] is not None:
            visible(visible_projects(self.actor).filter(pk=criteria["project_id"]))
        visible(Membership.objects.filter(
            organisation_id=self.actor.organisation_id, pk=self.actor.id,
        ).only("id").select_for_update(no_key=True))
        report = requester_reports(self.actor).filter(idempotency_key=key).first()
        if report is None:
            at = now()
            report = requester_reports(self.actor).create(
                organisation_id=self.actor.organisation_id, requester_membership_id=self.actor.id,
                idempotency_key=key, time_zone=self.organisation.time_zone, created_at=at, updated_at=at, **criteria,
            )
            append_activity(self.actor, "report", report.id, "requested", at, after={
                "requesterId": str(self.actor.id),
                "fromDate": report.from_date.isoformat(), "toDate": report.to_date.isoformat(),
                "projectId": str(report.project_id) if report.project_id is not None else None,
                "timeZone": report.time_zone, "state": report.state,
            })
            generate_report.delay_on_commit(self.actor.organisation_id, report.id)
            status = 202
        else:
            if any(getattr(report, field) != value for field, value in criteria.items()):
                raise Problem("idempotency_key_conflict")
            status = 200
        return Response(ReportRepresentation(report).data, status=status, headers={
            "Location": f"/organisations/{self.actor.organisation_id}/reports/{report.id}",
        })


class ReportAccess(OrganisationAccess):
    def has_permission(self, request, view):
        super().has_permission(request, view)
        report_id = path_id(view.kwargs["reportId"], "reportId")
        if "see_reports" not in view.actor.permission_names:
            raise Problem("not_found")
        view.target = visible(requester_reports(view.actor).filter(pk=report_id))
        return True


class ReportDetail(OrganisationView):
    permission_classes = [IsAuthenticated, ReportAccess]

    def get(self, request, **kwargs):
        query(request)
        return Response(ReportRepresentation(self.target).data)


class ReportDownload(ReportDetail):
    def get(self, request, **kwargs):
        query(request)
        if self.target.state != "ready":
            raise Problem("report_not_ready")
        return stream_object(
            self.target.object_key, CSV_MEDIA_TYPE, f'attachment; filename="report-{self.target.id}.csv"',
        )


class ReadFlag(serializers.Field):
    def to_internal_value(self, value):
        if type(value) is not bool:
            invalid("invalid_type")
        if not value:
            invalid("invalid_value")
        return value


class MarkRead(StrictSerializer):
    read = ReadFlag()


class NotificationEventRepresentation(serializers.Serializer):
    type = serializers.CharField(source="event")
    record = serializers.SerializerMethodField()
    workOrderNumber = serializers.IntegerField(source="work_order_number", allow_null=True)
    workOrderTitle = serializers.CharField(source="work_order_title", allow_null=True)
    taskTitle = serializers.CharField(source="task_title", allow_null=True)

    def get_record(self, event):
        return {"type": event.record_type, "id": str(event.record_id)}


class NotificationRepresentation(RecordRepresentation):
    actor = serializers.SerializerMethodField()
    occurredAt = UTCInstantField(source="event_at")
    events = NotificationEventRepresentation(many=True)
    readAt = UTCInstantField(source="read_at", allow_null=True)

    def get_actor(self, notification):
        if notification.actor_type == "worker":
            return {"type": "worker"}
        member = notification.actor_membership
        return {"id": str(member.id), "name": member.user.name if member.user_id else None}


class Notifications(OrganisationView):
    organisation_lock_methods = ()

    def rows(self):
        return Notification.objects.filter(organisation_id=self.actor.organisation_id, recipient_membership_id=self.actor.id)

    def get(self, request, **kwargs):
        params = page_parameters(request, read=query_choice(("true", "false")))
        rows = self.rows()
        if params["read"] is not None:
            rows = rows.filter(read_at__isnull=params["read"] == "false")
        events = NotificationEvent.objects.filter(organisation_id=self.actor.organisation_id).order_by("position")
        rows = rows.select_related("actor_membership__user").defer("actor_membership__user__password_hash").prefetch_related(
            Prefetch("events", queryset=events),
        )
        return Response(page(rows.order_by(*CREATION_ORDER), params, NotificationRepresentation))

    def mark_read(self, request, rows):
        query(request)
        body(request, MarkRead)
        rows.filter(read_at__isnull=True).update(read_at=Now(), updated_at=Now())
        return Response(status=204)

    def patch(self, request, **kwargs):
        return self.mark_read(request, self.rows())


class NotificationDetail(Notifications):
    http_method_names = ["patch", "options"]

    def patch(self, request, **kwargs):
        notification_id = path_id(kwargs["notificationId"], "notificationId")
        rows = self.rows().filter(pk=notification_id)
        if not rows.exists():
            raise Problem("not_found")
        return self.mark_read(request, rows)
