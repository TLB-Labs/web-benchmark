import re
from datetime import UTC, date, datetime

from rest_framework import serializers

from benchmark.wire import StrictSerializer, UNSIGNED
from directory.serializers import (
    ChoiceField, EmailField, IdField, NameField, NON_WHITESPACE, Patch,
    Reference, StringField, UTCInstantField, VersionedRepresentation, VersionField, invalid,
)

from .models import ARCHIVE_STATES, OPEN_WORK_ORDER_STATES, PRIORITIES
from .queries import TASK_ORDER, minor_value, order_tasks, project_rollup, task_rollup


MULTILINE_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
INPUT_INSTANT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-5][0-9]"
    r"(?:\.[0-9]{1,3})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
WORK_ORDER_ACTIONS = ("approve", "complete", "sign_off", "refuse_sign_off", "cancel")
TASK_ACTIONS = ("start", "block", "unblock", "finish", "cancel")


class MultilineField(StringField):
    def __init__(self, limit, **kwargs):
        self.limit = limit
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        value = super().to_internal_value(data).replace("\r\n", "\n").replace("\r", "\n")
        if not 1 <= len(value) <= self.limit:
            invalid("out_of_range")
        if MULTILINE_CONTROL.search(value) or not NON_WHITESPACE.search(value):
            invalid("invalid_format")
        return value


class PhoneField(StringField):
    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if not re.fullmatch(r"\+[1-9][0-9]{1,14}", value):
            invalid("invalid_format")
        return value


class CalendarDateField(StringField):
    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if not DATE.fullmatch(value):
            invalid("invalid_format")
        try:
            return date.fromisoformat(value)
        except ValueError:
            invalid("invalid_format")


class InputInstantField(StringField):
    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if not INPUT_INSTANT.fullmatch(value) or value.endswith("-00:00"):
            invalid("invalid_format")
        try:
            return datetime.fromisoformat(value).astimezone(UTC)
        except (ValueError, OverflowError):
            invalid("invalid_format")


class BoundedIntegerField(serializers.Field):
    def __init__(self, minimum, maximum, **kwargs):
        self.minimum = minimum
        self.maximum = maximum
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        if type(data) is not int:
            invalid("invalid_type")
        if not self.minimum <= data <= self.maximum:
            invalid("out_of_range")
        return data


class MinorAmountField(StringField):
    def __init__(self, maximum, **kwargs):
        self.maximum = maximum
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if not UNSIGNED.fullmatch(value):
            invalid("invalid_format")
        if len(value) > len(str(self.maximum)) or int(value) > self.maximum:
            invalid("out_of_range")
        return int(value)


class ArchivePatch(Patch):
    state = ChoiceField(ARCHIVE_STATES, required=False)

    def validate(self, attrs):
        if "state" in attrs and attrs.keys() != {"version", "state"}:
            invalid("invalid_combination")
        return super().validate(attrs)


class CustomerFields(StrictSerializer):
    contactName = NameField(120, source="contact_name", required=False, allow_null=True)
    email = EmailField(required=False, allow_null=True)
    phone = PhoneField(required=False, allow_null=True)
    postalAddress = MultilineField(500, source="postal_address", required=False, allow_null=True)
    notes = MultilineField(4000, required=False, allow_null=True)


class CustomerCreate(CustomerFields):
    name = NameField(160)


class CustomerPatch(CustomerFields, ArchivePatch):
    name = NameField(160, required=False)


class ProjectFields(StrictSerializer):
    description = MultilineField(4000, required=False, allow_null=True)


class ProjectCreate(ProjectFields):
    customerId = IdField(source="customer_id")
    name = NameField(160)
    budgetMinor = MinorAmountField(1_000_000_000_000, source="budget_minor")


class ProjectPatch(ProjectFields, ArchivePatch):
    name = NameField(160, required=False)
    budgetMinor = MinorAmountField(1_000_000_000_000, source="budget_minor", required=False)


class WorkOrderFields(StrictSerializer):
    description = MultilineField(4000, required=False, allow_null=True)
    priority = ChoiceField(PRIORITIES, required=False)
    dueDate = CalendarDateField(source="due_date", required=False, allow_null=True)


class WorkOrderCreate(WorkOrderFields):
    projectId = IdField(source="project_id")
    title = NameField(160)
    ownerId = IdField(source="owner_membership_id")


class WorkOrderPatch(WorkOrderFields, Patch):
    title = NameField(160, required=False)
    ownerId = IdField(source="owner_membership_id", required=False)


class WorkOrderTransition(StrictSerializer):
    version = VersionField()
    action = ChoiceField(WORK_ORDER_ACTIONS)


class WorkOrderCancellation(WorkOrderTransition):
    reason = MultilineField(500)


class DistinctTaskIds(serializers.ListField):
    child = IdField()
    default_error_messages = {"not_a_list": "Expected a list."}

    def to_internal_value(self, data):
        if not isinstance(data, list):
            invalid("invalid_type")
        if not data:
            invalid("out_of_range")
        ids = super().to_internal_value(data)
        if len(set(ids)) != len(ids):
            invalid("duplicate")
        return ids


class RefuseSignOff(WorkOrderCancellation):
    taskIds = DistinctTaskIds(source="task_ids")


class TaskFields(StrictSerializer):
    description = MultilineField(4000, required=False, allow_null=True)
    assigneeId = IdField(source="assignee_membership_id", required=False, allow_null=True)
    scheduledStart = InputInstantField(source="scheduled_start", required=False, allow_null=True)
    scheduledEnd = InputInstantField(source="scheduled_end", required=False, allow_null=True)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if ("scheduled_start" in attrs) != ("scheduled_end" in attrs):
            invalid("invalid_combination")
        start = attrs.get("scheduled_start", getattr(self.instance, "scheduled_start", None))
        end = attrs.get("scheduled_end", getattr(self.instance, "scheduled_end", None))
        assignee = attrs.get("assignee_membership_id", getattr(self.instance, "assignee_membership_id", None))
        if (start is None) != (end is None) or (start is not None and (assignee is None or start >= end)):
            invalid("invalid_combination")
        return attrs


class TaskCreate(TaskFields):
    title = NameField(160)
    position = BoundedIntegerField(1, 1_000_000)
    estimatedMinutes = BoundedIntegerField(0, 525_600, source="estimated_minutes")
    hourlyRateMinor = MinorAmountField(1_000_000_000, source="hourly_rate_minor")


class TaskPatch(TaskFields, Patch):
    title = NameField(160, required=False)
    position = BoundedIntegerField(1, 1_000_000, required=False)
    estimatedMinutes = BoundedIntegerField(0, 525_600, source="estimated_minutes", required=False)
    hourlyRateMinor = MinorAmountField(1_000_000_000, source="hourly_rate_minor", required=False)


class TaskTransition(StrictSerializer):
    version = VersionField()
    action = ChoiceField(TASK_ACTIONS)


class TaskReasonTransition(TaskTransition):
    reason = MultilineField(500)


class FinishTask(TaskTransition):
    actualMinutes = BoundedIntegerField(0, 525_600, source="actual_minutes")


class CustomerSummary(VersionedRepresentation):
    name = serializers.CharField()
    state = serializers.CharField()


class CustomerDetail(CustomerSummary):
    contactName = serializers.CharField(source="contact_name", allow_null=True)
    email = serializers.CharField(allow_null=True)
    phone = serializers.CharField(allow_null=True)
    postalAddress = serializers.CharField(source="postal_address", allow_null=True)
    notes = serializers.CharField(allow_null=True)


class ProjectSummary(VersionedRepresentation):
    name = serializers.CharField()
    state = serializers.CharField()
    customer = Reference()
    budgetMinor = serializers.CharField(source="budget_minor")


class ProjectDetail(ProjectSummary):
    description = serializers.CharField(allow_null=True)

    def to_representation(self, project):
        return super().to_representation(project) | project_rollup(self.context["actor"], project)


class WorkOrderProjectReference(Reference):
    customer = Reference()


class MembershipReference(Reference):
    name = serializers.CharField(source="user.name")


class WorkOrderSummary(VersionedRepresentation):
    title = serializers.CharField()
    number = serializers.IntegerField()
    state = serializers.CharField()
    priority = serializers.CharField()
    dueDate = serializers.DateField(source="due_date", allow_null=True)
    overdue = serializers.SerializerMethodField()
    owner = MembershipReference(source="owner_membership")
    project = Reference()

    def get_overdue(self, order):
        return (
            order.state in OPEN_WORK_ORDER_STATES and order.due_date is not None
            and order.due_date < self.context["today"]
        )


class WorkOrderDetail(WorkOrderSummary):
    project = WorkOrderProjectReference()
    description = serializers.CharField(allow_null=True)
    lastReason = serializers.CharField(source="last_reason", allow_null=True)
    closedAt = UTCInstantField(source="closed_at", allow_null=True)

    def to_representation(self, order):
        tasks = order_tasks(order)
        estimated, actual, progress = task_rollup(tasks)
        preview = tasks.select_related("assignee_membership__user").order_by(*TASK_ORDER)[:10]
        return super().to_representation(order) | {
            "estimatedValueMinor": str(estimated),
            "actualValueMinor": str(actual),
            "progressPercent": progress,
            "taskPreview": TaskPreview(preview, many=True).data,
        }


class TaskPreview(serializers.Serializer):
    id = serializers.CharField()
    title = serializers.CharField()
    state = serializers.CharField()
    position = serializers.IntegerField()
    assignee = MembershipReference(source="assignee_membership", allow_null=True)


class TaskDetail(TaskPreview, VersionedRepresentation):
    workOrderId = serializers.CharField(source="work_order_id")
    description = serializers.CharField(allow_null=True)
    estimatedMinutes = serializers.IntegerField(source="estimated_minutes")
    actualMinutes = serializers.IntegerField(source="actual_minutes", allow_null=True)
    hourlyRateMinor = serializers.CharField(source="hourly_rate_minor")
    scheduledStart = UTCInstantField(source="scheduled_start", allow_null=True)
    scheduledEnd = UTCInstantField(source="scheduled_end", allow_null=True)
    lastReason = serializers.CharField(source="last_reason", allow_null=True)
    estimatedValueMinor = serializers.SerializerMethodField()
    actualValueMinor = serializers.SerializerMethodField()

    def get_estimatedValueMinor(self, task):
        return str(minor_value(task.estimated_minutes, task.hourly_rate_minor))

    def get_actualValueMinor(self, task):
        if task.state == "done":
            return str(minor_value(task.actual_minutes, task.hourly_rate_minor))
        return None
