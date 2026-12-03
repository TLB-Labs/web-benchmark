import re
from pathlib import Path
from typing import Annotated, Literal, Self, get_args

from pydantic import AfterValidator, BeforeValidator, BaseModel, ConfigDict, Field, SecretStr, model_validator
from pydantic_core import PydanticCustomError

from ..wire import BIGINT_MAX, ID, INTEGER_MAX


WHITE_SPACE = " \u0009\u000a\u000b\u000c\u000d\u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
EMAIL = re.compile(
    r"(?=.{1,64}@)[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
)
ZONE_NAMES = frozenset(
    line.strip() for line in Path(__file__).with_name("time-zones.txt").read_text(encoding="utf-8").splitlines()
    if line.strip() and not line.startswith("#")
)
ZONE_SHAPE = re.compile(r"[A-Za-z0-9_+.-]+(?:/[A-Za-z0-9_+.-]+)*")


def required_name(maximum: int):
    def parse(value: str) -> str:
        value = value.strip(" ")
        if len(value) > maximum:
            raise PydanticCustomError("out_of_range", "The name is too long.")
        if not value.strip(WHITE_SPACE) or CONTROLS.search(value):
            raise PydanticCustomError("invalid_format", "The name must be nonblank single-line text.")
        return value

    return parse


def email_address(value: str) -> str:
    value = value.strip(" ")
    if len(value) > 254:
        raise PydanticCustomError("out_of_range", "The email is too long.")
    if not EMAIL.fullmatch(value):
        raise PydanticCustomError("invalid_format", "The email format is invalid.")
    return value.lower()


def password_value(value: SecretStr) -> SecretStr:
    raw = value.get_secret_value()
    if not 8 <= len(raw) <= 64 or len(raw.encode("utf-8")) > 72:
        raise PydanticCustomError("out_of_range", "The password length is out of range.")
    if "\x00" in raw:
        raise PydanticCustomError("invalid_format", "The password contains a NUL.")
    return value


def time_zone(value: str) -> str:
    if len(value) > 64:
        raise PydanticCustomError("out_of_range", "The time zone is too long.")
    if not ZONE_SHAPE.fullmatch(value):
        raise PydanticCustomError("invalid_format", "The time zone format is invalid.")
    if value not in ZONE_NAMES:
        raise PydanticCustomError("invalid_value", "The time zone is not in the supported inventory.")
    return value


def bigint_id(value: str) -> str:
    if not ID.fullmatch(value):
        raise PydanticCustomError("invalid_format", "The ID format is invalid.")
    identifier = int(value)
    if identifier > BIGINT_MAX:
        raise PydanticCustomError("out_of_range", "The ID exceeds bigint.")
    return value


PermissionName = Literal[
    "update_organisation", "manage_memberships", "manage_roles", "manage_customers",
    "manage_projects", "see_all_work", "manage_work_orders", "approve_work_orders",
    "sign_off_work_orders", "own_work_orders", "be_assigned_tasks", "contribute",
    "see_activity_log", "see_reports",
]
PERMISSION_ORDER: tuple[PermissionName, ...] = get_args(PermissionName)


def string_value(value):
    if not isinstance(value, str):
        raise PydanticCustomError("invalid_type", "Expected a string.")
    return value


def canonical_grants(values: list[PermissionName]) -> list[PermissionName]:
    names = set(values)
    if len(values) != len(names):
        raise PydanticCustomError("duplicate", "Each permission may appear once.")
    return [name for name in PERMISSION_ORDER if name in names]


Name = Annotated[str, AfterValidator(required_name(120))]
RoleName = Annotated[str, AfterValidator(required_name(80))]
Email = Annotated[str, AfterValidator(email_address)]
Password = Annotated[SecretStr, AfterValidator(password_value)]
TimeZone = Annotated[str, AfterValidator(time_zone)]
Id = Annotated[str, AfterValidator(bigint_id)]
Version = Annotated[int, Field(ge=1, le=INTEGER_MAX)]
Grants = Annotated[list[Annotated[PermissionName, BeforeValidator(string_value)]], AfterValidator(canonical_grants)]
MembershipState = Literal["invited", "active", "suspended"]


class Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class Patch(Input):
    version: Version

    @model_validator(mode="after")
    def needs_change(self) -> Self:
        if self.model_fields_set == {"version"}:
            raise PydanticCustomError("invalid_combination", "Supply at least one mutable field.")
        return self


class OrganisationSettings(Input):
    name: Name
    currency: Annotated[Literal["EUR", "GBP", "JPY", "KWD", "USD"], BeforeValidator(string_value)]
    time_zone: TimeZone = Field(alias="timeZone")


class Credentials(Input):
    email: Email
    password: Password


class Registration(Credentials):
    name: Name
    # Omission uses the default. The strict field type rejects explicit null.
    organisation: OrganisationSettings = Field(default=None)


class OrganisationPatch(Patch):
    name: Name = Field(default=None)
    time_zone: TimeZone = Field(default=None, alias="timeZone")


class MembershipCreate(Input):
    email: Email
    role_id: Id = Field(alias="roleId")


class MembershipPatch(Patch):
    role_id: Id = Field(default=None, alias="roleId")
    state: Annotated[Literal["active", "suspended"], BeforeValidator(string_value)] = Field(default=None)


class RoleCreate(Input):
    name: RoleName
    permissions: Grants


class RolePatch(Patch):
    name: RoleName = Field(default=None)
    permissions: Grants = Field(default=None)
