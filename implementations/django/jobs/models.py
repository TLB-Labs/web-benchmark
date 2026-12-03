from django.db import models

from directory.models import Membership, OrganisationRecord
from work.models import Project


REPORT_STATES = ("queued", "running", "ready", "failed")


class Report(OrganisationRecord):
    requester_membership = models.ForeignKey(Membership, on_delete=models.DO_NOTHING, db_constraint=False)
    project = models.ForeignKey(Project, on_delete=models.DO_NOTHING, db_constraint=False, null=True)
    idempotency_key = models.UUIDField()
    from_date = models.DateField()
    to_date = models.DateField()
    time_zone = models.TextField()
    state = models.TextField(db_default="queued")
    attempt_number = models.PositiveIntegerField(db_default=0)
    object_key = models.TextField(null=True)
    finished_at = models.DateTimeField(null=True)
    failure_code = models.TextField(null=True)

    class Meta(OrganisationRecord.Meta):
        db_table = "reports"


class Notification(OrganisationRecord):
    command_id = models.UUIDField()
    recipient_membership = models.ForeignKey(
        Membership, on_delete=models.DO_NOTHING, db_constraint=False, related_name="+",
    )
    actor_type = models.TextField()
    actor_membership = models.ForeignKey(
        Membership, on_delete=models.DO_NOTHING, db_constraint=False, null=True, related_name="+",
    )
    report = models.ForeignKey(Report, on_delete=models.DO_NOTHING, db_constraint=False, null=True)
    event_at = models.DateTimeField()
    read_at = models.DateTimeField(null=True)

    class Meta(OrganisationRecord.Meta):
        db_table = "notifications"


class NotificationEvent(OrganisationRecord):
    notification = models.ForeignKey(
        Notification, on_delete=models.DO_NOTHING, db_constraint=False, related_name="events",
    )
    position = models.PositiveIntegerField()
    event = models.TextField()
    record_type = models.TextField()
    record_id = models.BigIntegerField()
    work_order_number = models.BigIntegerField(null=True)
    work_order_title = models.TextField(null=True)
    task_title = models.TextField(null=True)

    class Meta(OrganisationRecord.Meta):
        db_table = "notification_events"


class JobAttempt(models.Model):
    id = models.UUIDField(primary_key=True)
    queue = models.CharField(max_length=32)
    starts = models.PositiveSmallIntegerField(default=0)
    finished_at = models.DateTimeField(null=True)
    failed_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "django_job_attempts"
        indexes = [
            models.Index(fields=("queue",), condition=models.Q(failed_at__isnull=False), name="django_job_failed_queue_idx"),
        ]
