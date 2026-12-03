from collections import defaultdict
from datetime import datetime
from uuid import uuid4

from django.utils.timezone import now

from directory.models import Membership
from directory.queries import with_grants

from .models import Notification, NotificationEvent


EVENT_ORDER = (
    "task_unassigned", "task_assigned", "task_blocked", "task_reopened",
    "work_order_approved", "work_order_signed_off", "work_order_sign_off_refused",
    "work_order_owner_changed", "work_order_completed", "work_order_cancelled", "comment_added",
)


class NotificationBatch:
    def __init__(self, actor, at):
        self.actor = actor
        self.at = at
        self.recipients = defaultdict(dict)

    def add(self, event, record_type, record_id, recipients, order, task=None):
        snapshot = {
            "event": event, "record_type": record_type, "record_id": record_id,
            "work_order_number": order.number, "work_order_title": order.title,
            "task_title": task.title if task is not None else None,
        }
        sort_key = (EVENT_ORDER.index(event), str(record_id))
        for recipient in set(recipients) - {None, self.actor.id}:
            self.recipients[recipient][sort_key] = snapshot

    def enqueue(self):
        from .tasks import deliver_notifications

        if not self.recipients:
            return
        active = Membership.objects.filter(
            organisation_id=self.actor.organisation_id, state="active", id__in=self.recipients,
        ).order_by("id").values_list("id", flat=True)
        batch = [
            [member, [event for _, event in sorted(self.recipients[member].items())]]
            for member in active
        ]
        if batch:
            deliver_notifications.delay_on_commit(self.actor.organisation_id, self.actor.id, self.at.isoformat(), batch)


def sign_off_recipients(organisation_id):
    members = with_grants(Membership.objects.filter(organisation_id=organisation_id, state="active"), "role_id")
    return members.filter(
        permission_names__contains=["see_all_work", "sign_off_work_orders"],
    ).values_list("id", flat=True)


def write_notifications(command_id, organisation_id, actor_id, occurred_at, batch):
    at = now()
    occurred_at = datetime.fromisoformat(occurred_at)
    Notification.objects.bulk_create([
        Notification(
            organisation_id=organisation_id, command_id=command_id, recipient_membership_id=recipient,
            actor_type="membership", actor_membership_id=actor_id, event_at=occurred_at, created_at=at, updated_at=at,
        )
        for recipient, _ in batch
    ], ignore_conflicts=True)
    notifications = dict(Notification.objects.filter(
        organisation_id=organisation_id, command_id=command_id,
    ).values_list("recipient_membership_id", "id"))
    NotificationEvent.objects.bulk_create([
        NotificationEvent(
            organisation_id=organisation_id, notification_id=notifications[recipient], position=position,
            created_at=at, updated_at=at, **event,
        )
        for recipient, events in batch
        for position, event in enumerate(events, start=1)
    ], ignore_conflicts=True)


def notify_report(report, at):
    if not Membership.objects.filter(
        organisation_id=report.organisation_id, pk=report.requester_membership_id, state="active",
    ).exists():
        return
    notification = Notification.objects.create(
        organisation_id=report.organisation_id, command_id=uuid4(), recipient_membership_id=report.requester_membership_id,
        actor_type="worker", report=report, event_at=at, created_at=at, updated_at=at,
    )
    NotificationEvent.objects.create(
        organisation_id=report.organisation_id, notification=notification, position=1,
        event=f"report_{report.state}", record_type="report", record_id=report.id, created_at=at, updated_at=at,
    )
