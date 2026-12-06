from django.db.models import BigIntegerField, Count, Exists, ExpressionWrapper, F, Func, OuterRef, Q, Sum, TextField, Value
from django.db.models.functions import Cast, Collate

from benchmark.wire import BIGINT_MAX, INTEGER_MAX, query, query_integer
from directory.serializers import ASCII_LOWER

from .models import OPEN_WORK_ORDER_STATES, WORK_ORDER_STATES, Customer, Project, Task, WorkOrder


ASCII_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
ASCII_LOWERCASE = "abcdefghijklmnopqrstuvwxyz"
ASCII_ID = Collate(Cast("id", TextField()), "C")
CREATION_ORDER = ("-created_at", ASCII_ID)
TASK_ORDER = ("position", ASCII_ID)


def assigned_tasks(organisation_id, membership_id):
    return Task.objects.filter(
        organisation_id=organisation_id, work_order_id=OuterRef("pk"), assignee_membership_id=membership_id,
    )


def visible_work_orders(actor):
    rows = WorkOrder.objects.filter(organisation_id=actor.organisation_id)
    if "see_all_work" not in actor.permission_names:
        owned = rows.filter(owner_membership_id=actor.id).order_by().values("pk")
        assigned = Task.objects.filter(
            organisation_id=actor.organisation_id, assignee_membership_id=actor.id,
        ).order_by().values("work_order_id")
        rows = rows.filter(pk__in=owned.union(assigned))
    return rows


def visible_projects(actor):
    rows = Project.objects.filter(organisation_id=actor.organisation_id)
    if "see_all_work" not in actor.permission_names:
        rows = rows.filter(Exists(visible_work_orders(actor).filter(project_id=OuterRef("pk"))))
    return rows


def visible_customers(actor):
    rows = Customer.objects.filter(organisation_id=actor.organisation_id)
    if "see_all_work" not in actor.permission_names:
        rows = rows.filter(Exists(visible_projects(actor).filter(customer_id=OuterRef("pk"))))
    return rows


def visible_tasks(actor):
    rows = Task.objects.filter(organisation_id=actor.organisation_id)
    if "see_all_work" not in actor.permission_names:
        rows = rows.filter(work_order_id__in=visible_work_orders(actor).values("pk"))
    return rows


def order_tasks(order):
    return Task.objects.filter(organisation_id=order.organisation_id, work_order_id=order.id)


def page_parameters(request, **filters):
    return query(
        request, offset=query_integer(0, INTEGER_MAX, default=0), limit=query_integer(1, 100, default=25), **filters,
    )


def page(rows, parameters, representation, *, total=None, **context):
    offset, limit = parameters["offset"], parameters["limit"]
    if total is None:
        total = rows.count()
    items = representation(rows[offset:offset + limit], many=True, context=context).data
    return {"items": items, "offset": offset, "limit": limit, "total": total}


def search(rows, column, value, *, match_number=False):
    folded = Func(column, Value(ASCII_UPPER), Value(ASCII_LOWERCASE), function="translate", output_field=TextField())
    rows = rows.alias(search_text=Collate(folded, "C"))
    matches = Q(search_text__contains=value.translate(ASCII_LOWER))
    if match_number and value.isascii() and value.isdecimal() and not value.startswith("0") and len(value) <= 19:
        number = int(value)
        if number <= BIGINT_MAX:
            matches |= Q(number=number)
    return rows.filter(matches)


def overdue_orders(today):
    return Q(state__in=OPEN_WORK_ORDER_STATES, due_date__isnull=False, due_date__lt=today)


def minor_value(minutes, rate):
    return (minutes * rate + 30) // 60


def task_value(minutes):
    # The bigint rate promotes the product before integer division.
    return ExpressionWrapper((F(minutes) * F("hourly_rate_minor") + 30) / 60, output_field=BigIntegerField())


def estimated_total(tasks):
    return tasks.exclude(state="cancelled").aggregate(value=Sum(task_value("estimated_minutes"), default=0))["value"]


def task_rollup(tasks, *, committed_only=False):
    eligible = ~Q(state="cancelled")
    done = Q(state="done")
    estimated_filter = Q(work_order__approved_at__isnull=False) if committed_only else Q()
    totals = tasks.aggregate(
        estimated=Sum(task_value("estimated_minutes"), filter=eligible & estimated_filter, default=0),
        actual=Sum(task_value("actual_minutes"), filter=done, default=0),
        eligible=Count("id", filter=eligible & estimated_filter),
        done=Count("id", filter=done & estimated_filter),
    )
    progress = 100 * totals["done"] // totals["eligible"] if totals["eligible"] else 0
    return totals["estimated"], totals["actual"], progress


def committed_value(project):
    return estimated_total(Task.objects.filter(
        organisation_id=project.organisation_id, work_order__project_id=project.id,
        work_order__approved_at__isnull=False,
    ))


def project_rollup(actor, project):
    orders = visible_work_orders(actor).filter(project_id=project.id)
    counts = dict(orders.values("state").annotate(total=Count("id")).values_list("state", "total"))
    tasks = Task.objects.filter(organisation_id=project.organisation_id, work_order_id__in=orders.values("pk"))
    committed, actual, progress = task_rollup(tasks, committed_only=True)
    return {
        "committedMinor": str(committed),
        "actualValueMinor": str(actual),
        "remainingMinor": str(project.budget_minor - committed),
        "progressPercent": progress,
        "workOrderCountsByState": {state: counts.get(state, 0) for state in WORK_ORDER_STATES},
        "workScope": "all" if "see_all_work" in actor.permission_names else "visible",
    }
