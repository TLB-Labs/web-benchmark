import re
from pathlib import Path

from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from benchmark.clock import instant
from benchmark.wire import BIGINT_MAX, INTEGER_MAX, StrictSerializer


TIME_ZONES = frozenset(Path(__file__).with_name("time-zones.txt").read_text(encoding="utf-8").splitlines())
CURRENCIES = ("EUR", "GBP", "JPY", "KWD", "USD")
MEMBERSHIP_STATES = ("invited", "active", "suspended")
PERMISSIONS = (
    "update_organisation", "manage_memberships", "manage_roles", "manage_customers", "manage_projects",
    "see_all_work", "manage_work_orders", "approve_work_orders", "sign_off_work_orders", "own_work_orders",
    "be_assigned_tasks", "contribute", "see_activity_log", "see_reports",
)
ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
NON_WHITESPACE = re.compile(r"[^\u0009-\u000d\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
EMAIL = re.compile(
    r"(?=.{1,64}@)[A-Za-z0-9!#$%&'*+/=?^`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^`{|}~-]+)*"
    r"@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
)


def invalid(code):
    raise ValidationError("Invalid field.", code=code)


class StringField(serializers.Field):
    def to_internal_value(self, data):
        if not isinstance(data, str):
            invalid("invalid_type")
        return data


class NameField(StringField):
    def __init__(self, limit, **kwargs):
        self.limit = limit
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        value = super().to_internal_value(data).strip(" ")
        if not value or len(value) > self.limit:
            invalid("out_of_range")
        if CONTROL.search(value) or not NON_WHITESPACE.search(value):
            invalid("invalid_format")
        return value


class EmailField(StringField):
    def to_internal_value(self, data):
        value = super().to_internal_value(data).strip(" ")
        if len(value) > 254:
            invalid("out_of_range")
        if not EMAIL.fullmatch(value):
            invalid("invalid_format")
        return value.translate(ASCII_LOWER)


class PasswordField(StringField):
    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if not 8 <= len(value) <= 64 or len(value.encode("utf-8")) > 72:
            invalid("out_of_range")
        if "\x00" in value:
            invalid("invalid_format")
        return value


class TimeZoneField(StringField):
    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if len(value) > 64:
            invalid("out_of_range")
        if not re.fullmatch(r"[A-Za-z0-9_+.-]+(?:/[A-Za-z0-9_+.-]+)*", value):
            invalid("invalid_format")
        if value not in TIME_ZONES:
            invalid("invalid_value")
        return value


class ChoiceField(StringField):
    def __init__(self, choices, **kwargs):
        self.choices = choices
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if value not in self.choices:
            invalid("invalid_value")
        return value


class IdField(StringField):
    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) > BIGINT_MAX:
            invalid("invalid_format")
        return int(value)


class VersionField(serializers.Field):
    def to_internal_value(self, data):
        if type(data) is not int:
            invalid("invalid_type")
        if not 1 <= data <= INTEGER_MAX:
            invalid("out_of_range")
        return data


class GrantsField(serializers.ListField):
    child = ChoiceField(PERMISSIONS)
    default_error_messages = {"not_a_list": "Expected a list."}

    def to_internal_value(self, data):
        if not isinstance(data, list):
            invalid("invalid_type")
        grants = super().to_internal_value(data)
        unique = set(grants)
        if len(unique) != len(grants):
            invalid("duplicate")
        return [name for name in PERMISSIONS if name in unique]


class OrganisationSettings(StrictSerializer):
    name = NameField(120)
    currency = ChoiceField(CURRENCIES)
    timeZone = TimeZoneField(source="time_zone")


class Credentials(StrictSerializer):
    email = EmailField()
    password = PasswordField(write_only=True)


class Registration(Credentials):
    name = NameField(120)
    organisation = OrganisationSettings(required=False)


class Patch(StrictSerializer):
    version = VersionField()

    def validate(self, attrs):
        if attrs.keys() == {"version"}:
            invalid("invalid_combination")
        return attrs


class OrganisationPatch(Patch):
    name = NameField(120, required=False)
    timeZone = TimeZoneField(source="time_zone", required=False)


class MembershipCreate(StrictSerializer):
    email = EmailField()
    roleId = IdField(source="role_id")


class MembershipPatch(Patch):
    roleId = IdField(source="role_id", required=False)
    state = ChoiceField(("active", "suspended"), required=False)


class RoleCreate(StrictSerializer):
    name = NameField(80)
    permissions = GrantsField()


class RolePatch(Patch):
    name = NameField(80, required=False)
    permissions = GrantsField(required=False)


class Reference(serializers.Serializer):
    id = serializers.CharField()
    name = serializers.CharField()


class UTCInstantField(serializers.DateTimeField):
    def to_representation(self, value):
        return instant(value)


class RecordRepresentation(serializers.Serializer):
    id = serializers.CharField()
    createdAt = UTCInstantField(source="created_at")
    updatedAt = UTCInstantField(source="updated_at")


class UserRepresentation(RecordRepresentation):
    name = serializers.CharField()
    email = serializers.SerializerMethodField()

    def get_email(self, user):
        return user.email.strip(" ").translate(ASCII_LOWER)


class VersionedRepresentation(RecordRepresentation):
    version = serializers.IntegerField()


class OrganisationRepresentation(VersionedRepresentation):
    name = serializers.CharField()
    currency = serializers.CharField()
    timeZone = serializers.CharField(source="time_zone")


class RoleRepresentation(VersionedRepresentation):
    name = serializers.CharField()
    permissions = serializers.ListField(source="permission_names")


class MembershipRepresentation(VersionedRepresentation):
    userId = serializers.CharField(source="user_id", allow_null=True)
    name = serializers.CharField(source="user.name", allow_null=True)
    role = Reference()
    state = serializers.CharField()

    def to_representation(self, member):
        data = super().to_representation(member)
        if self.context.get("show_email"):
            data["email"] = member.email
        return data


class MyMembershipRepresentation(MembershipRepresentation):
    organisation = Reference()
    permissions = serializers.ListField(source="permission_names")
