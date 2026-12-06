from zoneinfo import ZoneInfo

from functools import reduce
from operator import or_

from django.db.models import Count, Q
from rest_framework import serializers
from rest_framework.response import Response

from benchmark.clock import instant, observation_time
from benchmark.problems import Problem, violation
from benchmark.wire import query, query_choice, query_id
from directory.models import ActivityRecord
from directory.permissions import require_grant
from directory.serializers import RecordRepresentation, UTCInstantField
from directory.views import OrganisationView
from jobs.models import Report

from .models import TASK_STATES, WORK_ORDER_STATES, Task
from .queries import ASCII_ID, overdue_orders, page, page_parameters, visible_customers, visible_projects, visible_work_orders


DIRECTORY_TYPES = ("organisation", "membership", "role")
WORK_TYPES = ("customer", "project", "work_order", "task", "comment", "attachment")
ACTIVITY_TYPES = (*DIRECTORY_TYPES, *WORK_TYPES, "report")


def activity_visibility(actor):
    if "see_all_work" in actor.permission_names:
        branches = [Q(record_type__in=(*DIRECTORY_TYPES, *WORK_TYPES))]
    else:
        projects = visible_projects(actor).values("pk")
        orders = visible_work_orders(actor).values("pk")
        branches = [
            Q(record_type__in=DIRECTORY_TYPES),
            Q(record_type="customer", record_id__in=visible_customers(actor).values("pk")),
            Q(record_type="project", record_id__in=projects),
            Q(record_type="work_order", record_id__in=orders),
            Q(record_type="attachment", parent_type="project", parent_id__in=projects),
            Q(record_type__in=("task", "comment", "attachment"), work_order_id__isnull=False,
              work_order_id__in=orders) & ~Q(parent_type="project"),
        ]
    if "see_reports" in actor.permission_names:
        branches.append(Q(record_type="report", record_id__in=Report.objects.filter(
            organisation_id=actor.organisation_id, requester_membership_id=actor.id,
        ).values("pk")))
    return branches


class ActivityRepresentation(RecordRepresentation):
    actor = serializers.SerializerMethodField()
    action = serializers.CharField()
    record = serializers.SerializerMethodField()
    occurredAt = UTCInstantField(source="occurred_at")
    before = serializers.SerializerMethodField()
    after = serializers.SerializerMethodField()

    def get_actor(self, activity):
        actor = activity.actor_membership
        return {"id": str(actor.id), "name": actor.user.name if actor.user_id else None}

    def get_record(self, activity):
        return {"type": activity.record_type, "id": str(activity.record_id)}

    def values(self, activity, values):
        if values is not None and activity.record_type == "membership" and not self.context["show_email"]:
            return {field: value for field, value in values.items() if field != "email"}
        return values

    def get_before(self, activity):
        return self.values(activity, activity.before_values)

    def get_after(self, activity):
        return self.values(activity, activity.after_values)


class ActivityRecords(OrganisationView):
    def get(self, request, **kwargs):
        require_grant(self.actor, "see_activity_log")
        params = page_parameters(
            request, recordType=query_choice(ACTIVITY_TYPES), recordId=query_id,
        )
        rows = ActivityRecord.objects.filter(organisation_id=self.actor.organisation_id)
        if params["recordType"] is not None:
            rows = rows.filter(record_type=params["recordType"])
            if params["recordId"] is not None:
                rows = rows.filter(record_id=params["recordId"])
        elif params["recordId"] is not None:
            raise Problem("invalid_parameters", [violation("query", "recordId", "invalid_combination")])
        branches = activity_visibility(self.actor)
        # Count disjoint visibility branches independently so each can use its own index.
        total = sum(rows.filter(branch).count() for branch in branches)
        rows = rows.filter(reduce(or_, branches)).select_related("actor_membership__user").defer(
            "actor_membership__user__password_hash",
        )
        return Response(page(
            rows.order_by("-occurred_at", ASCII_ID), params, ActivityRepresentation,
            total=total, show_email="manage_memberships" in self.actor.permission_names,
        ))


class Dashboard(OrganisationView):
    def get(self, request, **kwargs):
        query(request)
        as_of = observation_time()
        today = as_of.astimezone(ZoneInfo(self.actor.organisation.time_zone)).date()
        customers = visible_customers(self.actor).filter(state="active")
        projects = visible_projects(self.actor).filter(state="active", customer_id__in=customers.values("pk"))
        orders = visible_work_orders(self.actor).filter(project_id__in=projects.values("pk"))
        tasks = Task.objects.filter(organisation_id=self.actor.organisation_id, work_order_id__in=orders.values("pk"))

        order_counts = {row["state"]: row for row in orders.values("state").annotate(
            total=Count("id"), overdue=Count("id", filter=overdue_orders(today)),
        )}
        task_counts = dict(tasks.values("state").annotate(total=Count("id")).values_list("state", "total"))
        return Response({
            "asOf": instant(as_of),
            "activeCustomerCount": customers.count(),
            "activeProjectCount": projects.count(),
            "workOrderCountsByState": {state: order_counts.get(state, {}).get("total", 0) for state in WORK_ORDER_STATES},
            "taskCountsByState": {state: task_counts.get(state, 0) for state in TASK_STATES},
            "overdueWorkOrderCount": sum(row["overdue"] for row in order_counts.values()),
        })
