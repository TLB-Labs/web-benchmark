from datetime import date, datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, Text
from sqlmodel import Field, Relationship, SQLModel

from ..models import Membership, OrganisationRecord, identity, organisation_key, timestamp


REPORT_STATES = ("queued", "running", "ready", "failed")


class Report(OrganisationRecord, table=True):
    __tablename__ = "reports"
    __table_args__ = (
        organisation_key("requester_membership_id", "memberships"),
        organisation_key("project_id", "projects"),
    )

    id: int | None = identity()
    requester_membership_id: int = Field(sa_type=BigInteger)
    project_id: int | None = Field(default=None, sa_type=BigInteger)
    idempotency_key: UUID
    from_date: date
    to_date: date
    time_zone: str = Field(sa_type=Text)
    state: str = Field(default="queued", sa_type=Text)
    attempt_number: int = 0
    object_key: str | None = Field(default=None, sa_type=Text)
    finished_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    failure_code: str | None = Field(default=None, sa_type=Text)


class Notification(OrganisationRecord, table=True):
    __tablename__ = "notifications"
    __table_args__ = (
        organisation_key("recipient_membership_id", "memberships"),
        organisation_key("actor_membership_id", "memberships"),
        organisation_key("report_id", "reports"),
    )

    id: int | None = identity()
    command_id: UUID
    recipient_membership_id: int = Field(sa_type=BigInteger)
    actor_type: str = Field(sa_type=Text)
    actor_membership_id: int | None = Field(default=None, sa_type=BigInteger)
    report_id: int | None = Field(default=None, sa_type=BigInteger)
    event_at: datetime = timestamp()
    read_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))

    actor: Membership | None = Relationship(sa_relationship_kwargs={
        "foreign_keys": "[Notification.organisation_id, Notification.actor_membership_id]",
    })
    events: list["NotificationEvent"] = Relationship(sa_relationship_kwargs={"order_by": "NotificationEvent.position"})


class NotificationEvent(OrganisationRecord, table=True):
    __tablename__ = "notification_events"
    __table_args__ = (organisation_key("notification_id", "notifications"),)

    id: int | None = identity()
    notification_id: int = Field(sa_type=BigInteger)
    position: int
    event: str = Field(sa_type=Text)
    record_type: str = Field(sa_type=Text)
    record_id: int = Field(sa_type=BigInteger)
    work_order_number: int | None = Field(default=None, sa_type=BigInteger)
    work_order_title: str | None = Field(default=None, sa_type=Text)
    task_title: str | None = Field(default=None, sa_type=Text)


class JobAttempt(SQLModel, table=True):
    __tablename__ = "fastapi_job_attempts"

    id: UUID = Field(primary_key=True)
    queue: str = Field(sa_type=Text)
    starts: int = 0
    finished_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    failed_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
