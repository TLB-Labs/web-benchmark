from datetime import date, datetime

from sqlalchemy import BigInteger, Date, Text, UniqueConstraint
from sqlmodel import Field, Relationship

from ..models import (
    Membership, OrganisationRecord, VersionedOrganisationRecord, identity, organisation_key,
    organisation_pair, timestamp,
)


OPEN_ORDERS = ("draft", "approved", "in_progress")
FINAL_ORDERS = ("closed", "cancelled")
ORDER_STATES = (*OPEN_ORDERS, "completed", *FINAL_ORDERS)
PRIORITIES = ("low", "normal", "high", "urgent")
UNFINISHED_TASKS = ("to_do", "in_progress", "blocked")
TASK_STATES = (*UNFINISHED_TASKS, "done", "cancelled")


class Customer(VersionedOrganisationRecord, table=True):
    __tablename__ = "customers"
    __table_args__ = (organisation_pair(),)

    id: int | None = identity()
    name: str = Field(sa_type=Text)
    contact_name: str | None = Field(default=None, sa_type=Text)
    email: str | None = Field(default=None, sa_type=Text)
    phone: str | None = Field(default=None, sa_type=Text)
    postal_address: str | None = Field(default=None, sa_type=Text)
    notes: str | None = Field(default=None, sa_type=Text)
    state: str = Field(default="active", sa_type=Text)


class Project(VersionedOrganisationRecord, table=True):
    __tablename__ = "projects"
    __table_args__ = (organisation_pair(), organisation_key("customer_id", "customers"))

    id: int | None = identity()
    customer_id: int = Field(sa_type=BigInteger)
    name: str = Field(sa_type=Text)
    description: str | None = Field(default=None, sa_type=Text)
    budget_minor: int = Field(sa_type=BigInteger)
    state: str = Field(default="active", sa_type=Text)

    customer: Customer = Relationship(sa_relationship_kwargs={
        "primaryjoin": "and_(Project.organisation_id == Customer.organisation_id, foreign(Project.customer_id) == Customer.id)",
    })


class WorkOrder(VersionedOrganisationRecord, table=True):
    __tablename__ = "work_orders"
    __table_args__ = (
        organisation_pair(),
        UniqueConstraint("organisation_id", "number"),
        organisation_key("owner_membership_id", "memberships"),
        organisation_key("project_id", "projects"),
    )

    id: int | None = identity()
    project_id: int = Field(sa_type=BigInteger)
    owner_membership_id: int = Field(sa_type=BigInteger)
    number: int = Field(sa_type=BigInteger)
    title: str = Field(sa_type=Text)
    description: str | None = Field(default=None, sa_type=Text)
    priority: str = Field(default="normal", sa_type=Text)
    due_date: date | None = Field(default=None, sa_type=Date)
    state: str = Field(default="draft", sa_type=Text)
    last_reason: str | None = Field(default=None, sa_type=Text)
    approved_at: datetime | None = timestamp(default=None)
    closed_at: datetime | None = timestamp(default=None)

    project: Project = Relationship(sa_relationship_kwargs={
        "primaryjoin": "and_(WorkOrder.organisation_id == Project.organisation_id, foreign(WorkOrder.project_id) == Project.id)",
    })
    owner: Membership = Relationship(sa_relationship_kwargs={
        "primaryjoin": "and_(WorkOrder.organisation_id == Membership.organisation_id, foreign(WorkOrder.owner_membership_id) == Membership.id)",
    })


class Task(VersionedOrganisationRecord, table=True):
    __tablename__ = "tasks"
    __table_args__ = (
        organisation_pair(),
        organisation_key("assignee_membership_id", "memberships"),
        organisation_key("work_order_id", "work_orders"),
    )

    id: int | None = identity()
    work_order_id: int = Field(sa_type=BigInteger)
    assignee_membership_id: int | None = Field(default=None, sa_type=BigInteger)
    title: str = Field(sa_type=Text)
    description: str | None = Field(default=None, sa_type=Text)
    position: int
    estimated_minutes: int
    actual_minutes: int | None = None
    hourly_rate_minor: int = Field(sa_type=BigInteger)
    scheduled_start: datetime | None = timestamp(default=None)
    scheduled_end: datetime | None = timestamp(default=None)
    state: str = Field(default="to_do", sa_type=Text)
    last_reason: str | None = Field(default=None, sa_type=Text)

    assignee: Membership | None = Relationship(sa_relationship_kwargs={
        "primaryjoin": "and_(Task.organisation_id == Membership.organisation_id, foreign(Task.assignee_membership_id) == Membership.id)",
    })


# Only the deletion metadata is needed here. The platform owns the full tables.
class Comment(VersionedOrganisationRecord, table=True):
    __tablename__ = "comments"
    __table_args__ = (
        organisation_key("task_id", "tasks"),
        organisation_key("work_order_id", "work_orders"),
        organisation_key("author_membership_id", "memberships"),
    )

    id: int | None = identity()
    task_id: int | None = Field(default=None, sa_type=BigInteger)
    work_order_id: int | None = Field(default=None, sa_type=BigInteger)
    author_membership_id: int = Field(sa_type=BigInteger)
    body: str = Field(sa_type=Text)

    author: Membership = Relationship()


class Attachment(OrganisationRecord, table=True):
    __tablename__ = "attachments"
    __table_args__ = (
        organisation_key("task_id", "tasks"),
        organisation_key("work_order_id", "work_orders"),
        organisation_key("project_id", "projects"),
        organisation_key("uploader_membership_id", "memberships"),
    )

    id: int | None = identity()
    task_id: int | None = Field(default=None, sa_type=BigInteger)
    work_order_id: int | None = Field(default=None, sa_type=BigInteger)
    project_id: int | None = Field(default=None, sa_type=BigInteger)
    uploader_membership_id: int = Field(sa_type=BigInteger)
    file_name: str = Field(sa_type=Text)
    media_type: str = Field(sa_type=Text)
    size_bytes: int
    object_key: str = Field(sa_type=Text)

    uploader: Membership = Relationship()
