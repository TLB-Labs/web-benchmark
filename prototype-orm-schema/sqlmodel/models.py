from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, Column, ForeignKeyConstraint, Identity, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import TIMESTAMP
from sqlmodel import Field, Relationship, SQLModel


def owned_fk(local, remote):
    return ForeignKeyConstraint(["organisation_id", local], [f"{remote}.organisation_id", f"{remote}.id"])


def org_pair():
    return UniqueConstraint("organisation_id", "id")


def parent_id(*, nullable=False):
    return Field(default=None, sa_type=BigInteger, nullable=nullable)


def timestamp():
    return Field(sa_type=TIMESTAMP(timezone=True, precision=6), nullable=False, sa_column_kwargs={"server_default": text("now()")})


def identifier():
    return Field(default=None, sa_column=Column(BigInteger, Identity(), primary_key=True))


class Record(SQLModel):
    created_at: datetime = timestamp()
    updated_at: datetime = timestamp()


class Organisation(Record, table=True):
    __tablename__ = "organisations"
    id: int | None = identifier()
    name: str = Field(sa_type=Text)


class Owned(Record):
    organisation_id: int = Field(sa_type=BigInteger, foreign_key="organisations.id", nullable=False)


class Membership(Owned, table=True):
    __tablename__ = "memberships"
    id: int | None = identifier()
    __table_args__ = (org_pair(),)
    invited_email: str = Field(sa_type=Text)


class Project(Owned, table=True):
    __tablename__ = "projects"
    id: int | None = identifier()
    __table_args__ = (org_pair(),)
    title: str = Field(sa_type=Text)


class WorkOrderCounter(Owned, table=True):
    __tablename__ = "work_order_counters"
    id: int | None = identifier()
    __table_args__ = (UniqueConstraint("organisation_id"), CheckConstraint("last_number >= 0"))
    last_number: int = Field(sa_column=Column(BigInteger, nullable=False, server_default=text("0")))


def association(parent, child, foreign_key):
    # Include the organisation in each SQL join. Only write the parent ID when
    # assigning the relationship, since several relationships share organisation_id.
    return {
        "primaryjoin": f"and_({parent}.organisation_id == {child}.organisation_id, "
        f"{parent}.id == foreign({child}.{foreign_key}))",
    }


class WorkOrder(Owned, table=True):
    __tablename__ = "work_orders"
    id: int | None = identifier()
    __table_args__ = (
        org_pair(), UniqueConstraint("organisation_id", "number"), CheckConstraint("number > 0"),
        owned_fk("project_id", "projects"), owned_fk("owner_membership_id", "memberships"),
    )
    project_id: int = parent_id()
    owner_membership_id: int = parent_id()
    number: int = Field(sa_type=BigInteger)
    title: str = Field(sa_type=Text)
    tasks: list["Task"] = Relationship(back_populates="work_order", sa_relationship_kwargs=association("WorkOrder", "Task", "work_order_id"))
    comments: list["Comment"] = Relationship(back_populates="work_order", sa_relationship_kwargs=association("WorkOrder", "Comment", "work_order_id"))


class Task(Owned, table=True):
    __tablename__ = "tasks"
    id: int | None = identifier()
    __table_args__ = (org_pair(), owned_fk("work_order_id", "work_orders"), owned_fk("assignee_membership_id", "memberships"))
    work_order_id: int = parent_id()
    assignee_membership_id: int | None = parent_id(nullable=True)
    title: str = Field(sa_type=Text)
    work_order: WorkOrder = Relationship(back_populates="tasks", sa_relationship_kwargs=association("WorkOrder", "Task", "work_order_id"))
    comments: list["Comment"] = Relationship(back_populates="task", sa_relationship_kwargs=association("Task", "Comment", "task_id"))


class Comment(Owned, table=True):
    __tablename__ = "comments"
    id: int | None = identifier()
    __table_args__ = (
        CheckConstraint("num_nonnulls(work_order_id, task_id) = 1"),
        owned_fk("author_membership_id", "memberships"), owned_fk("work_order_id", "work_orders"), owned_fk("task_id", "tasks"),
    )
    author_membership_id: int = parent_id()
    work_order_id: int | None = parent_id(nullable=True)
    task_id: int | None = parent_id(nullable=True)
    body: str = Field(sa_type=Text)
    work_order: WorkOrder | None = Relationship(back_populates="comments", sa_relationship_kwargs=association("WorkOrder", "Comment", "work_order_id"))
    task: Task | None = Relationship(back_populates="comments", sa_relationship_kwargs=association("Task", "Comment", "task_id"))


class Attachment(Owned, table=True):
    __tablename__ = "attachments"
    id: int | None = identifier()
    __table_args__ = (
        CheckConstraint("num_nonnulls(project_id, work_order_id, task_id) = 1"),
        owned_fk("uploader_membership_id", "memberships"), owned_fk("project_id", "projects"),
        owned_fk("work_order_id", "work_orders"), owned_fk("task_id", "tasks"),
    )
    uploader_membership_id: int = parent_id()
    project_id: int | None = parent_id(nullable=True)
    work_order_id: int | None = parent_id(nullable=True)
    task_id: int | None = parent_id(nullable=True)
    object_key: str = Field(sa_type=Text, unique=True)
    task: Task | None = Relationship(sa_relationship_kwargs=association("Task", "Attachment", "task_id"))
