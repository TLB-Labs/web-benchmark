from io import BytesIO

from benchmark.problems import Problem
from benchmark.wire import JSON_MEDIA, StrictJSONParser, path_id
from directory.permissions import OrganisationAccess, require_grant
from directory.queries import visible

from .models import Task
from .queries import visible_customers, visible_projects, visible_tasks, visible_work_orders
from .serializers import TASK_ACTIONS, WORK_ORDER_ACTIONS


def can_manage(actor, order):
    return order.owner_membership_id == actor.id or "manage_work_orders" in actor.permission_names


def transition_action(request):
    if JSON_MEDIA.fullmatch(request.content_type.strip()):
        payload = request.data
    else:
        # The contract checks permission for a decodable action before
        # validating the declared media type. Reuse the strict decoder.
        try:
            payload = StrictJSONParser().parse(BytesIO(request.body))
        except Problem as exc:
            if exc.code != "malformed_request":
                raise
            return None
    if isinstance(payload, dict) and isinstance(payload.get("action"), str):
        return payload["action"]
    return None


class WorkAccess(OrganisationAccess):
    def has_permission(self, request, view):
        super().has_permission(request, view)
        actor = view.actor
        match view.kwargs:
            case {"customerId": raw_id}:
                view.target = visible(visible_customers(actor).filter(pk=path_id(raw_id, "customerId")))
            case {"projectId": raw_id}:
                rows = visible_projects(actor).select_related("customer")
                view.target = visible(rows.filter(pk=path_id(raw_id, "projectId")))
            case {"workOrderId": raw_id}:
                rows = visible_work_orders(actor).select_related("project__customer", "owner_membership__user")
                rows = rows.defer("owner_membership__user__password_hash")
                view.target = visible(rows.filter(pk=path_id(raw_id, "workOrderId")))
            case {"taskId": raw_id}:
                rows = visible_tasks(actor).select_related("work_order", "assignee_membership__user")
                rows = rows.defer("assignee_membership__user__password_hash")
                view.target = visible(rows.filter(pk=path_id(raw_id, "taskId")))

        if request.method in view.organisation_lock_methods:
            self.check_write(request, view)
        return True

    def check_write(self, request, view):
        require_grant(view.actor, view.manage_grant)


class OrderAccess(WorkAccess):
    def check_write(self, request, view):
        target = view.target
        order = target.work_order if isinstance(target, Task) else target
        if order is None:
            require_grant(view.actor, "manage_work_orders")
        elif not can_manage(view.actor, order):
            raise Problem("forbidden")


class TransitionAccess(WorkAccess):
    def check_write(self, request, view):
        action = view.transition_action = transition_action(request)
        target, actor = view.target, view.actor
        if isinstance(target, Task):
            if action in TASK_ACTIONS and not (
                can_manage(actor, target.work_order) or (action != "cancel" and target.assignee_membership_id == actor.id)
            ):
                raise Problem("forbidden")
        elif action in WORK_ORDER_ACTIONS:
            if action == "complete":
                if not can_manage(actor, target):
                    raise Problem("forbidden")
            else:
                require_grant(actor, {
                    "approve": "approve_work_orders",
                    "sign_off": "sign_off_work_orders",
                    "refuse_sign_off": "sign_off_work_orders",
                    "cancel": "manage_work_orders",
                }[action])
