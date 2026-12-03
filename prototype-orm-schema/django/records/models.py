from django.db import models
from django.db.models.functions import Now


class Record(models.Model):
    created_at = models.DateTimeField(db_default=Now())
    updated_at = models.DateTimeField(db_default=Now())

    class Meta:
        abstract = True
        managed = False


class Organisation(Record):
    name = models.TextField()

    class Meta(Record.Meta):
        db_table = "organisations"


class Owned(Record):
    organisation = models.ForeignKey(Organisation, on_delete=models.DO_NOTHING)

    class Meta(Record.Meta):
        abstract = True


class Membership(Owned):
    invited_email = models.TextField()

    class Meta(Owned.Meta):
        db_table = "memberships"


class Project(Owned):
    title = models.TextField()

    class Meta(Owned.Meta):
        db_table = "projects"


class WorkOrderCounter(Owned):
    organisation = models.OneToOneField(Organisation, on_delete=models.DO_NOTHING)
    last_number = models.BigIntegerField(db_default=0)

    class Meta(Owned.Meta):
        db_table = "work_order_counters"


def parent(model, *, related_name="+", null=False):
    # The SQL migration owns the composite constraint.
    return models.ForeignKey(
        model, on_delete=models.DO_NOTHING, db_constraint=False,
        related_name=related_name, null=null,
    )


class WorkOrder(Owned):
    project = parent(Project)
    owner_membership = parent(Membership)
    number = models.BigIntegerField()
    title = models.TextField()

    class Meta(Owned.Meta):
        db_table = "work_orders"


class Task(Owned):
    work_order = parent(WorkOrder, related_name="tasks")
    assignee_membership = parent(Membership, null=True)
    title = models.TextField()

    class Meta(Owned.Meta):
        db_table = "tasks"


class Comment(Owned):
    author_membership = parent(Membership)
    work_order = parent(WorkOrder, related_name="comments", null=True)
    task = parent(Task, related_name="comments", null=True)
    body = models.TextField()

    class Meta(Owned.Meta):
        db_table = "comments"


class Attachment(Owned):
    uploader_membership = parent(Membership)
    project = parent(Project, null=True)
    work_order = parent(WorkOrder, null=True)
    task = parent(Task, null=True)
    object_key = models.TextField(unique=True)

    class Meta(Owned.Meta):
        db_table = "attachments"
