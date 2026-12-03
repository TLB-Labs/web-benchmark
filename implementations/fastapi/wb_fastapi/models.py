from datetime import datetime

from sqlalchemy import BigInteger, Column, ForeignKeyConstraint, Identity, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP
from sqlmodel import Field, Relationship, SQLModel


def timestamp(**kwargs):
    return Field(sa_type=TIMESTAMP(timezone=True, precision=6), **kwargs)


def server_timestamp():
    return timestamp(nullable=False, sa_column_kwargs={"server_default": text("now()")})


def organisation_key(column, target, **kwargs):
    return ForeignKeyConstraint(
        ["organisation_id", column], [f"{target}.organisation_id", f"{target}.id"], **kwargs,
    )


def organisation_pair():
    return UniqueConstraint("organisation_id", "id")


def identity():
    return Field(default=None, sa_column=Column(BigInteger, Identity(), primary_key=True))


class Record(SQLModel):
    id: int | None = None
    created_at: datetime = server_timestamp()
    updated_at: datetime = server_timestamp()


class VersionedRecord(Record):
    version: int = Field(default=1, nullable=False)


class Organisation(VersionedRecord, table=True):
    __tablename__ = "organisations"

    id: int | None = identity()
    name: str = Field(sa_type=Text)
    currency: str = Field(sa_type=Text)
    time_zone: str = Field(sa_type=Text)


class OrganisationRecord(Record):
    organisation_id: int = Field(sa_type=BigInteger, foreign_key="organisations.id")


class VersionedOrganisationRecord(VersionedRecord):
    organisation_id: int = Field(sa_type=BigInteger, foreign_key="organisations.id")


class User(Record, table=True):
    __tablename__ = "users"

    id: int | None = identity()
    name: str = Field(sa_type=Text)
    email: str = Field(sa_type=Text)
    password_hash: str = Field(sa_type=Text, repr=False)


class Permission(Record, table=True):
    __tablename__ = "permissions"

    id: int | None = identity()
    name: str = Field(sa_type=Text, unique=True)


class Role(VersionedOrganisationRecord, table=True):
    __tablename__ = "roles"
    __table_args__ = (organisation_pair(),)

    id: int | None = identity()
    name: str = Field(sa_type=Text)
    is_administrator: bool = False
    ever_held: bool = False


class RolePermission(OrganisationRecord, table=True):
    __tablename__ = "role_permissions"
    __table_args__ = (
        organisation_key("role_id", "roles", ondelete="CASCADE"),
        UniqueConstraint("organisation_id", "role_id", "permission_id"),
    )

    id: int | None = identity()
    role_id: int = Field(sa_type=BigInteger)
    permission_id: int = Field(sa_type=BigInteger, foreign_key="permissions.id")


class Membership(VersionedOrganisationRecord, table=True):
    __tablename__ = "memberships"
    __table_args__ = (
        organisation_pair(),
        organisation_key("role_id", "roles"),
        UniqueConstraint("user_id", "organisation_id"),
    )

    id: int | None = identity()
    user_id: int | None = Field(default=None, sa_type=BigInteger, foreign_key="users.id")
    invited_email: str | None = Field(default=None, sa_type=Text)
    role_id: int = Field(sa_type=BigInteger)
    state: str = Field(sa_type=Text)

    organisation: Organisation = Relationship()
    user: User | None = Relationship()
    # Scope the join to the organisation, and assign only the role ID.
    role: Role = Relationship(sa_relationship_kwargs={
        "primaryjoin": "and_(Membership.organisation_id == Role.organisation_id, foreign(Membership.role_id) == Role.id)",
    })


class Token(Record, table=True):
    __tablename__ = "tokens"

    id: int | None = identity()
    user_id: int = Field(sa_type=BigInteger, foreign_key="users.id")
    digest: str = Field(sa_column=Column(Text(collation="C"), nullable=False, unique=True), repr=False)
    issued_at: datetime = timestamp()
    expires_at: datetime = timestamp()

    user: User = Relationship()


class WorkOrderCounter(OrganisationRecord, table=True):
    __tablename__ = "work_order_counters"

    id: int | None = identity()
    organisation_id: int = Field(sa_type=BigInteger, foreign_key="organisations.id", unique=True)
    last_number: int = Field(default=0, sa_type=BigInteger, nullable=False)


class ActivityRecord(OrganisationRecord, table=True):
    __tablename__ = "activity_records"
    __table_args__ = (organisation_key("actor_membership_id", "memberships"),)

    id: int | None = identity()
    actor_membership_id: int = Field(sa_type=BigInteger)
    action: str = Field(sa_type=Text)
    record_type: str = Field(sa_type=Text)
    record_id: int = Field(sa_type=BigInteger)
    parent_type: str | None = Field(default=None, sa_type=Text)
    parent_id: int | None = Field(default=None, sa_type=BigInteger)
    work_order_id: int | None = Field(default=None, sa_type=BigInteger)
    occurred_at: datetime = timestamp()
    before_values: dict | None = Field(default=None, sa_type=JSONB(none_as_null=True))
    after_values: dict | None = Field(default=None, sa_type=JSONB(none_as_null=True))

    actor: Membership = Relationship()
