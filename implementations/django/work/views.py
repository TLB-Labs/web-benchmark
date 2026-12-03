import re
from zoneinfo import ZoneInfo

from django.db.models import Exists
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from benchmark.clock import observation_time
from benchmark.wire import BIGINT_MAX, INTEGER_MAX, body, query, query_choice, query_integer
from directory.serializers import NameField
from directory.views import OrganisationView

from . import serializers, services, tasks
from .models import ARCHIVE_STATES, PRIORITIES, WORK_ORDER_STATES
from .permissions import OrderAccess, TransitionAccess, WorkAccess
from .queries import (
    CREATION_ORDER, TASK_ORDER, assigned_tasks, order_tasks, overdue_orders, page, page_parameters, search,
    visible_customers, visible_projects, visible_work_orders,
)


def query_id(value):
    if value is not None:
        if not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) > BIGINT_MAX:
            raise ValueError("invalid_format")
        return int(value)
    return None


def query_search(value):
    if value is not None:
        try:
            return NameField(100).run_validation(value)
        except ValidationError as exc:
            raise ValueError(exc.get_codes()[0]) from exc
    return None


def archive_state(rows, state):
    return rows if state == "all" else rows.filter(state=state or "active")


def created(record, collection, data):
    return Response(data, status=201, headers={"Location": f"/organisations/{record.organisation_id}/{collection}/{record.id}"})


class WorkView(OrganisationView):
    permission_classes = [IsAuthenticated, WorkAccess]
    target = None

    def today(self):
        organisation = getattr(self, "organisation", None) or self.actor.organisation
        return observation_time().astimezone(ZoneInfo(organisation.time_zone)).date()


class Customers(WorkView):
    manage_grant = "manage_customers"

    def get(self, request, **kwargs):
        parameters = page_parameters(request, state=query_choice((*ARCHIVE_STATES, "all")), q=query_search)
        rows = archive_state(visible_customers(self.actor), parameters["state"]).order_by(*CREATION_ORDER)
        if parameters["q"] is not None:
            rows = search(rows, "name", parameters["q"])
        return Response(page(rows, parameters, serializers.CustomerSummary))

    def post(self, request, **kwargs):
        query(request)
        customer = services.create_customer(self.actor, **body(request, serializers.CustomerCreate))
        if "see_all_work" not in self.actor.permission_names:
            return Response(status=201)
        return created(customer, "customers", serializers.CustomerDetail(customer).data)


class CustomerDetail(WorkView):
    manage_grant = "manage_customers"

    def get(self, request, **kwargs):
        query(request)
        return Response(serializers.CustomerDetail(self.target).data)

    def patch(self, request, **kwargs):
        query(request)
        customer = services.update_customer(self.actor, self.target, **body(request, serializers.CustomerPatch))
        return Response(serializers.CustomerDetail(customer).data)


class Projects(WorkView):
    manage_grant = "manage_projects"

    def get(self, request, **kwargs):
        parameters = page_parameters(request, state=query_choice((*ARCHIVE_STATES, "all")), customerId=query_id)
        rows = archive_state(visible_projects(self.actor), parameters["state"])
        if parameters["customerId"] is not None:
            rows = rows.filter(customer_id=parameters["customerId"])
        return Response(page(rows.select_related("customer").order_by(*CREATION_ORDER), parameters, serializers.ProjectSummary))

    def post(self, request, **kwargs):
        query(request)
        project = services.create_project(self.actor, **body(request, serializers.ProjectCreate))
        if "see_all_work" not in self.actor.permission_names:
            return Response(status=201)
        data = serializers.ProjectDetail(project, context={"actor": self.actor}).data
        return created(project, "projects", data)


class ProjectDetail(WorkView):
    manage_grant = "manage_projects"

    def get(self, request, **kwargs):
        query(request)
        return Response(serializers.ProjectDetail(self.target, context={"actor": self.actor}).data)

    def patch(self, request, **kwargs):
        query(request)
        project = services.update_project(self.actor, self.target, **body(request, serializers.ProjectPatch))
        return Response(serializers.ProjectDetail(project, context={"actor": self.actor}).data)


class WorkOrders(WorkView):
    permission_classes = [IsAuthenticated, OrderAccess]

    def get(self, request, **kwargs):
        boolean = query_choice(("true", "false"))
        parameters = page_parameters(
            request, q=query_search, projectId=query_id, state=query_choice(WORK_ORDER_STATES),
            priority=query_choice(PRIORITIES), ownerId=query_id, assigneeId=query_id,
            overdue=boolean, includeArchived=boolean,
        )
        today = self.today()
        rows = visible_work_orders(self.actor)
        for parameter, column in (
            ("projectId", "project_id"), ("state", "state"), ("priority", "priority"), ("ownerId", "owner_membership_id"),
        ):
            if parameters[parameter] is not None:
                rows = rows.filter(**{column: parameters[parameter]})
        if parameters["assigneeId"] is not None:
            rows = rows.filter(Exists(assigned_tasks(self.actor.organisation_id, parameters["assigneeId"])))
        if parameters["includeArchived"] != "true":
            rows = rows.filter(project__state="active", project__customer__state="active")
        if parameters["overdue"] == "true":
            rows = rows.filter(overdue_orders(today))
        elif parameters["overdue"] == "false":
            rows = rows.exclude(overdue_orders(today))
        if parameters["q"] is not None:
            rows = search(rows, "title", parameters["q"], match_number=True)
        rows = rows.select_related("project", "owner_membership__user").defer("owner_membership__user__password_hash")
        return Response(page(rows.order_by("-number"), parameters, serializers.WorkOrderSummary, today=today))

    def post(self, request, **kwargs):
        query(request)
        order = services.create_work_order(self.actor, **body(request, serializers.WorkOrderCreate))
        if "see_all_work" not in self.actor.permission_names and order.owner_membership_id != self.actor.id:
            return Response(status=201)
        data = serializers.WorkOrderDetail(order, context={"today": self.today()}).data
        return created(order, "work-orders", data)


class WorkOrderDetail(WorkView):
    permission_classes = [IsAuthenticated, OrderAccess]

    def get(self, request, **kwargs):
        query(request)
        return Response(serializers.WorkOrderDetail(self.target, context={"today": self.today()}).data)

    def patch(self, request, **kwargs):
        query(request)
        services.update_work_order(self.actor, self.target, **body(request, serializers.WorkOrderPatch))
        if not visible_work_orders(self.actor).filter(id=self.target.id).exists():
            return Response(status=204)
        return Response(serializers.WorkOrderDetail(self.target, context={"today": self.today()}).data)


class WorkOrderTransitions(WorkView):
    permission_classes = [IsAuthenticated, TransitionAccess]

    def post(self, request, **kwargs):
        query(request)
        serializer = {
            "cancel": serializers.WorkOrderCancellation,
            "refuse_sign_off": serializers.RefuseSignOff,
        }.get(self.transition_action, serializers.WorkOrderTransition)
        services.transition_work_order(self.actor, self.target, **body(request, serializer))
        return Response(serializers.WorkOrderDetail(self.target, context={"today": self.today()}).data)


class Tasks(WorkView):
    permission_classes = [IsAuthenticated, OrderAccess]

    def get(self, request, **kwargs):
        parameters = page_parameters(request)
        rows = order_tasks(self.target).select_related("assignee_membership__user").defer("assignee_membership__user__password_hash")
        return Response(page(rows.order_by(*TASK_ORDER), parameters, serializers.TaskDetail))

    def post(self, request, **kwargs):
        query(request)
        task = tasks.create_task(self.actor, self.target, **body(request, serializers.TaskCreate))
        return created(task, "tasks", serializers.TaskDetail(task).data)


class TaskDetail(WorkView):
    permission_classes = [IsAuthenticated, OrderAccess]

    def get(self, request, **kwargs):
        query(request)
        return Response(serializers.TaskDetail(self.target).data)

    def patch(self, request, **kwargs):
        query(request)
        tasks.update_task(self.actor, self.target, **body(request, serializers.TaskPatch, instance=self.target))
        if not visible_work_orders(self.actor).filter(id=self.target.work_order_id).exists():
            return Response(status=204)
        return Response(serializers.TaskDetail(self.target).data)

    def delete(self, request, **kwargs):
        parameters = query(request, version=query_integer(1, INTEGER_MAX))
        tasks.delete_task(self.actor, self.target, parameters["version"])
        return Response(status=204)


class TaskTransitions(WorkView):
    permission_classes = [IsAuthenticated, TransitionAccess]

    def post(self, request, **kwargs):
        query(request)
        serializer = {
            "block": serializers.TaskReasonTransition,
            "cancel": serializers.TaskReasonTransition,
            "finish": serializers.FinishTask,
        }.get(self.transition_action, serializers.TaskTransition)
        tasks.transition_task(self.actor, self.target, **body(request, serializer))
        return Response(serializers.TaskDetail(self.target).data)
