from datetime import UTC, date, datetime
import re
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BeforeValidator, Field, model_validator
from pydantic_core import PydanticCustomError

from ..directory.schemas import (
    Email, Input, Name, Patch, Version, WHITE_SPACE, bigint_id, required_name, string_value,
)
from ..problems import FieldError, Problem
from ..wire import UNSIGNED


DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
INSTANT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-5][0-9]"
    r"(?:\.[0-9]{1,3})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
PHONE = re.compile(r"\+[1-9][0-9]{1,14}")
MULTILINE_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def multiline(maximum: int):
    def parse(value: str) -> str:
        value = value.replace("\r\n", "\n").replace("\r", "\n")
        if len(value) > maximum:
            raise PydanticCustomError("out_of_range", "The text is too long.")
        if not value.strip(WHITE_SPACE) or MULTILINE_CONTROLS.search(value):
            raise PydanticCustomError("invalid_format", "Expected nonblank text without control characters.")
        return value

    return parse


def phone_number(value: str) -> str:
    if not PHONE.fullmatch(value):
        raise PydanticCustomError("invalid_format", "The phone number format is invalid.")
    return value


def minor_amount(maximum: int):
    def parse(value) -> int:
        value = string_value(value)
        if not UNSIGNED.fullmatch(value):
            raise PydanticCustomError("invalid_format", "Expected a canonical unsigned amount.")
        if len(value) > len(str(maximum)) or int(value) > maximum:
            raise PydanticCustomError("out_of_range", "The amount is out of range.")
        return int(value)

    return parse


def parse_id(value) -> int:
    return int(bigint_id(string_value(value)))


def parse_date(value) -> date:
    value = string_value(value)
    if DATE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise PydanticCustomError("invalid_format", "Expected a Gregorian date.")


def parse_instant(value) -> datetime:
    value = string_value(value)
    if INSTANT.fullmatch(value) and not value.endswith("-00:00"):
        try:
            return datetime.fromisoformat(value).astimezone(UTC)
        except (ValueError, OverflowError):
            pass
    raise PydanticCustomError("invalid_format", "Expected a valid instant with a known offset.")


Name160 = Annotated[str, AfterValidator(required_name(160))]
Text500 = Annotated[str, AfterValidator(multiline(500))]
Text4000 = Annotated[str, AfterValidator(multiline(4000))]
Budget = Annotated[int, BeforeValidator(minor_amount(10**12))]
HourlyRate = Annotated[int, BeforeValidator(minor_amount(10**9))]
RecordId = Annotated[int, BeforeValidator(parse_id)]
Day = Annotated[date, BeforeValidator(parse_date)]
Instant = Annotated[datetime, BeforeValidator(parse_instant)]
Minutes = Annotated[int, Field(ge=0, le=525600)]
Position = Annotated[int, Field(ge=1, le=1000000)]
Priority = Annotated[Literal["low", "normal", "high", "urgent"], BeforeValidator(string_value)]


class ArchivePatch(Patch):
    state: Annotated[Literal["active", "archived"], BeforeValidator(string_value)] = None

    @model_validator(mode="after")
    def state_only(self) -> Self:
        if "state" in self.model_fields_set and self.model_fields_set != {"version", "state"}:
            raise PydanticCustomError("invalid_combination", "Send only state and version to change archive state.")
        return self


class CustomerFields(Input):
    contact_name: Name | None = Field(default=None, alias="contactName")
    email: Email | None = None
    phone: Annotated[str, AfterValidator(phone_number)] | None = None
    postal_address: Text500 | None = Field(default=None, alias="postalAddress")
    notes: Text4000 | None = None


class CustomerCreate(CustomerFields):
    name: Name160


class CustomerPatch(CustomerFields, ArchivePatch):
    name: Name160 = None


class ProjectCreate(Input):
    name: Name160
    customer_id: RecordId = Field(alias="customerId")
    budget_minor: Budget = Field(alias="budgetMinor")
    description: Text4000 | None = None


class ProjectPatch(ArchivePatch):
    name: Name160 = None
    budget_minor: Budget = Field(default=None, alias="budgetMinor")
    description: Text4000 | None = None


class OrderFields(Input):
    description: Text4000 | None = None
    due_date: Day | None = Field(default=None, alias="dueDate")


class OrderCreate(OrderFields):
    title: Name160
    project_id: RecordId = Field(alias="projectId")
    owner_membership_id: RecordId = Field(alias="ownerId")
    priority: Priority = "normal"


class OrderPatch(OrderFields, Patch):
    title: Name160 = None
    owner_membership_id: RecordId = Field(default=None, alias="ownerId")
    priority: Priority = None


class TaskFields(Input):
    description: Text4000 | None = None
    assignee_membership_id: RecordId | None = Field(default=None, alias="assigneeId")
    scheduled_start: Instant | None = Field(default=None, alias="scheduledStart")
    scheduled_end: Instant | None = Field(default=None, alias="scheduledEnd")

    @model_validator(mode="after")
    def endpoints_together(self) -> Self:
        if len(self.model_fields_set & {"scheduled_start", "scheduled_end"}) == 1:
            raise PydanticCustomError("invalid_combination", "Send both schedule endpoints together.")
        return self


class TaskCreate(TaskFields):
    title: Name160
    position: Position
    estimated_minutes: Minutes = Field(alias="estimatedMinutes")
    hourly_rate_minor: HourlyRate = Field(alias="hourlyRateMinor")


class TaskPatch(TaskFields, Patch):
    title: Name160 = None
    position: Position = None
    estimated_minutes: Minutes = Field(default=None, alias="estimatedMinutes")
    hourly_rate_minor: HourlyRate = Field(default=None, alias="hourlyRateMinor")


def check_schedule(assignee: int | None, start: datetime | None, end: datetime | None) -> None:
    if (start is None) != (end is None) or (start is not None and (assignee is None or start >= end)):
        raise Problem("validation_failed", FieldError("body", "", "invalid_combination"))


OrderAction = Literal["approve", "complete", "sign_off", "refuse_sign_off", "cancel"]
TaskAction = Literal["start", "block", "unblock", "finish", "cancel"]


class OrderTransition(Input):
    version: Version
    action: Annotated[OrderAction, BeforeValidator(string_value)]


class TaskTransition(Input):
    version: Version
    action: Annotated[TaskAction, BeforeValidator(string_value)]


class OrderCancel(OrderTransition):
    reason: Text500


def distinct_ids(values: list[int]) -> list[int]:
    if len(set(values)) != len(values):
        raise PydanticCustomError("duplicate", "Each task ID may appear once.")
    return values


class RefuseSignOff(OrderCancel):
    task_ids: Annotated[list[RecordId], Field(min_length=1), AfterValidator(distinct_ids)] = Field(alias="taskIds")


class TaskWithReason(TaskTransition):
    reason: Text500


class FinishTask(TaskTransition):
    actual_minutes: Minutes = Field(alias="actualMinutes")


ORDER_TRANSITIONS = {"cancel": OrderCancel, "refuse_sign_off": RefuseSignOff}
TASK_TRANSITIONS = {"block": TaskWithReason, "cancel": TaskWithReason, "finish": FinishTask}
