from django.db import models
from django.db.models.functions import Collate, Lower, Trim

from benchmark.models import Record, VersionedRecord


def folded(field):
    return Lower(Collate(Trim(field), "C"))


class Organisation(VersionedRecord):
    name = models.TextField()
    currency = models.TextField()
    time_zone = models.TextField()

    class Meta(VersionedRecord.Meta):
        db_table = "organisations"


class OrganisationRecord(Record):
    organisation = models.ForeignKey(Organisation, on_delete=models.DO_NOTHING)

    class Meta(Record.Meta):
        abstract = True


class User(Record):
    name = models.TextField()
    email = models.TextField()
    password_hash = models.TextField()

    class Meta(Record.Meta):
        db_table = "users"

    @property
    def is_authenticated(self):
        return True


class Token(Record):
    user = models.ForeignKey(User, on_delete=models.DO_NOTHING)
    digest = models.TextField()
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField()

    class Meta(Record.Meta):
        db_table = "tokens"


class Permission(Record):
    name = models.TextField()

    class Meta(Record.Meta):
        db_table = "permissions"
        ordering = ("id",)


class Role(OrganisationRecord, VersionedRecord):
    name = models.TextField()
    is_administrator = models.BooleanField(db_default=False)
    ever_held = models.BooleanField(db_default=False)

    class Meta(OrganisationRecord.Meta):
        db_table = "roles"


class RolePermission(OrganisationRecord):
    role = models.ForeignKey(Role, on_delete=models.DO_NOTHING, db_constraint=False, related_name="grants")
    permission = models.ForeignKey(Permission, on_delete=models.DO_NOTHING)

    class Meta(OrganisationRecord.Meta):
        db_table = "role_permissions"


class Membership(OrganisationRecord, VersionedRecord):
    user = models.ForeignKey(User, on_delete=models.DO_NOTHING, null=True)
    invited_email = models.TextField(null=True)
    role = models.ForeignKey(Role, on_delete=models.DO_NOTHING, db_constraint=False)
    state = models.TextField()

    class Meta(OrganisationRecord.Meta):
        db_table = "memberships"

    @property
    def email(self):
        return self.user.email.strip(" ").lower() if self.user_id else self.invited_email.strip(" ").lower()


class ActivityRecord(OrganisationRecord):
    actor_membership = models.ForeignKey(Membership, on_delete=models.DO_NOTHING, db_constraint=False)
    action = models.TextField()
    record_type = models.TextField()
    record_id = models.BigIntegerField()
    parent_type = models.TextField(null=True)
    parent_id = models.BigIntegerField(null=True)
    work_order_id = models.BigIntegerField(null=True)
    occurred_at = models.DateTimeField()
    before_values = models.JSONField(null=True)
    after_values = models.JSONField(null=True)

    class Meta(OrganisationRecord.Meta):
        db_table = "activity_records"
