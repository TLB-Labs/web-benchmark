"""Unmanaged mappings of the canonical work hierarchy."""

from django.db import models

from benchmark.models import VersionedRecord
from directory.models import Membership, OrganisationRecord


ARCHIVE_STATES = ("active", "archived")
OPEN_WORK_ORDER_STATES = ("draft", "approved", "in_progress")
FINAL_WORK_ORDER_STATES = ("closed", "cancelled")
WORK_ORDER_STATES = (*OPEN_WORK_ORDER_STATES, "completed", *FINAL_WORK_ORDER_STATES)
PRIORITIES = ("low", "normal", "high", "urgent")
UNFINISHED_TASK_STATES = ("to_do", "in_progress", "blocked")
TASK_STATES = (*UNFINISHED_TASK_STATES, "done", "cancelled")


class Customer(OrganisationRecord, VersionedRecord):
    name = models.TextField()
    contact_name = models.TextField(null=True)
    email = models.TextField(null=True)
    phone = models.TextField(null=True)
    postal_address = models.TextField(null=True)
    notes = models.TextField(null=True)
    state = models.TextField(db_default="active")

    class Meta(OrganisationRecord.Meta):
        db_table = "customers"


class Project(OrganisationRecord, VersionedRecord):
    customer = models.ForeignKey(Customer, on_delete=models.DO_NOTHING, db_constraint=False)
    name = models.TextField()
    description = models.TextField(null=True)
    budget_minor = models.BigIntegerField()
    state = models.TextField(db_default="active")

    class Meta(OrganisationRecord.Meta):
        db_table = "projects"


class WorkOrderCounter(OrganisationRecord):
    organisation = models.OneToOneField("directory.Organisation", on_delete=models.DO_NOTHING)
    last_number = models.BigIntegerField(db_default=0)

    class Meta(OrganisationRecord.Meta):
        db_table = "work_order_counters"


class WorkOrder(OrganisationRecord, VersionedRecord):
    project = models.ForeignKey(Project, on_delete=models.DO_NOTHING, db_constraint=False)
    owner_membership = models.ForeignKey(Membership, on_delete=models.DO_NOTHING, db_constraint=False)
    number = models.BigIntegerField()
    title = models.TextField()
    description = models.TextField(null=True)
    priority = models.TextField(db_default="normal")
    due_date = models.DateField(null=True)
    state = models.TextField(db_default="draft")
    last_reason = models.TextField(null=True)
    approved_at = models.DateTimeField(null=True)
    closed_at = models.DateTimeField(null=True)

    class Meta(OrganisationRecord.Meta):
        db_table = "work_orders"


class Task(OrganisationRecord, VersionedRecord):
    work_order = models.ForeignKey(WorkOrder, on_delete=models.DO_NOTHING, db_constraint=False)
    assignee_membership = models.ForeignKey(Membership, on_delete=models.DO_NOTHING, db_constraint=False, null=True)
    title = models.TextField()
    description = models.TextField(null=True)
    position = models.PositiveIntegerField()
    estimated_minutes = models.PositiveIntegerField()
    actual_minutes = models.PositiveIntegerField(null=True)
    hourly_rate_minor = models.BigIntegerField()
    scheduled_start = models.DateTimeField(null=True)
    scheduled_end = models.DateTimeField(null=True)
    state = models.TextField(db_default="to_do")
    last_reason = models.TextField(null=True)

    class Meta(OrganisationRecord.Meta):
        db_table = "tasks"


class Comment(OrganisationRecord, VersionedRecord):
    work_order = models.ForeignKey(WorkOrder, on_delete=models.DO_NOTHING, db_constraint=False, null=True)
    body = models.TextField()
    task = models.ForeignKey(Task, on_delete=models.DO_NOTHING, db_constraint=False, null=True)
    author_membership = models.ForeignKey(Membership, on_delete=models.DO_NOTHING, db_constraint=False)

    class Meta(OrganisationRecord.Meta):
        db_table = "comments"


class Attachment(OrganisationRecord):
    project = models.ForeignKey(Project, on_delete=models.DO_NOTHING, db_constraint=False, null=True)
    work_order = models.ForeignKey(WorkOrder, on_delete=models.DO_NOTHING, db_constraint=False, null=True)
    task = models.ForeignKey(Task, on_delete=models.DO_NOTHING, db_constraint=False, null=True)
    uploader_membership = models.ForeignKey(Membership, on_delete=models.DO_NOTHING, db_constraint=False)
    object_key = models.TextField()
    file_name = models.TextField()
    media_type = models.TextField()
    size_bytes = models.PositiveIntegerField()

    class Meta(OrganisationRecord.Meta):
        db_table = "attachments"
