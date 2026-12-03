import csv
from datetime import date, timedelta
from tempfile import TemporaryFile
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.db.models.functions import TruncDate

from benchmark.storage import put_object
from directory.models import Membership
from directory.queries import with_grants
from work.models import Task
from work.queries import ASCII_ID, minor_value, visible_work_orders

from .notifications import notify_report


CSV_HEADER = (
    "customer_name", "project_name", "work_order_number", "work_order_title", "work_order_closed_date",
    "task_title", "task_position", "assignee_name", "estimated_minutes", "actual_minutes",
    "estimated_value_minor", "actual_value_minor", "currency",
)
CSV_MEDIA_TYPE = "text/csv; charset=utf-8"


def safe_cell(value):
    if isinstance(value, str) and value and value[0] in "=+-@\t\r":
        return "'" + value
    return value


def report_rows(report, requester):
    # Bound the indexable UTC search conservatively, then apply the exact
    # local-date filter. This also handles midnight folds and skipped dates.
    orders = visible_work_orders(requester).filter(state="closed")
    if report.from_date > date.min + timedelta(days=1):
        lower = report.from_date - timedelta(days=1)
        orders = orders.filter(closed_at__gte=f"{lower}T00:00:00Z")
    if report.to_date < date.max - timedelta(days=2):
        upper = report.to_date + timedelta(days=2)
        orders = orders.filter(closed_at__lt=f"{upper}T00:00:00Z")
    if report.project_id is not None:
        orders = orders.filter(project_id=report.project_id)
    orders = orders.alias(local_closed=TruncDate("closed_at", tzinfo=ZoneInfo(report.time_zone))).filter(
        local_closed__range=(report.from_date, report.to_date),
    )
    return Task.objects.filter(
        organisation_id=report.organisation_id, state="done", work_order_id__in=orders.values("pk"),
    ).annotate(local_closed=TruncDate("work_order__closed_at", tzinfo=ZoneInfo(report.time_zone))).order_by(
        "work_order__number", "position", ASCII_ID,
    ).values_list(
        "work_order__project__customer__name", "work_order__project__name", "work_order__number",
        "work_order__title", "local_closed", "title", "position", "assignee_membership__user__name",
        "estimated_minutes", "actual_minutes", "hourly_rate_minor",
    )


def write_csv(report, file):
    requester = with_grants(Membership.objects.filter(
        organisation_id=report.organisation_id, pk=report.requester_membership_id,
    ).select_related("organisation"), "role_id").get()
    if requester.state != "active" or "see_reports" not in requester.permission_names:
        return False
    writer = csv.writer(file, lineterminator="\r\n")
    writer.writerow(CSV_HEADER)
    currency = requester.organisation.currency
    for *fields, rate in report_rows(report, requester).iterator(chunk_size=1000):
        estimated, actual = fields[-2:]
        writer.writerow([
            *(safe_cell(value) for value in fields), minor_value(estimated, rate), minor_value(actual, rate), currency,
        ])
    return True


def build_report(report, snapshot):
    with TemporaryFile(mode="w+", encoding="utf-8", newline="") as file:
        with snapshot:
            eligible = write_csv(report, file)
        if not eligible:
            return None
        file.flush()
        size = file.buffer.tell()
        file.seek(0)
        key = f"reports/{report.organisation_id}/{report.id}/{uuid4()}.csv"
        put_object(key, file.buffer, size, CSV_MEDIA_TYPE, read_timeout=125)
        return key


def publish(report, at, *, object_key=None, failure_code=None):
    report.object_key = object_key
    report.state = "ready" if object_key else "failed"
    report.finished_at = at
    report.updated_at = at
    report.failure_code = failure_code
    report.save(update_fields=["object_key", "state", "finished_at", "updated_at", "failure_code"])
    notify_report(report, at)
