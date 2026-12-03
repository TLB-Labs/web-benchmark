from collections import defaultdict
from datetime import datetime
from uuid import UUID

from sqlalchemy import distinct, func
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, select

from ..clock import utc_now
from ..directory.auth import Access
from ..models import Membership, Permission, RolePermission
from .broker import NOTIFICATIONS, enqueue
from .models import Notification, NotificationEvent


EVENT_ORDER = (
    "task_unassigned", "task_assigned", "task_blocked", "task_reopened",
    "work_order_approved", "work_order_signed_off", "work_order_sign_off_refused",
    "work_order_owner_changed", "work_order_completed", "work_order_cancelled", "comment_added",
)


def signers(db: Session, organisation_id: int):
    return db.exec(
        select(Membership.id)
        .join(RolePermission, (RolePermission.organisation_id == Membership.organisation_id)
              & (RolePermission.role_id == Membership.role_id))
        .join(Permission, Permission.id == RolePermission.permission_id)
        .where(Membership.organisation_id == organisation_id,
               Permission.name.in_(("see_all_work", "sign_off_work_orders")))
        .group_by(Membership.id).having(func.count(distinct(Permission.id)) == 2)
    ).all()


class NotificationBatch:
    def __init__(self):
        self.events = defaultdict(dict)

    def add(self, event: str, recipients, order, *, task=None, comment=None):
        if comment is not None:
            record_type, record_id = "comment", comment.id
        elif task is not None:
            record_type, record_id = "task", task.id
        else:
            record_type, record_id = "work_order", order.id
        key = (EVENT_ORDER.index(event), str(record_id))
        snapshot = {
            "event": event, "record_type": record_type, "record_id": record_id,
            "work_order_number": order.number, "work_order_title": order.title,
            "task_title": task.title if task else None,
        }
        for recipient in recipients:
            if recipient is not None:
                self.events[recipient][key] = snapshot

    def commit(self, db: Session, actor: Access, at: datetime):
        candidates = self.events.keys() - {actor.membership_id}
        recipients = db.exec(select(Membership.id).where(
            Membership.organisation_id == actor.organisation_id,
            Membership.id.in_(candidates), Membership.state == "active",
        )).all() if candidates else ()
        payload = [
            (recipient, [event for _, event in sorted(self.events[recipient].items())])
            for recipient in sorted(recipients)
        ]
        db.commit()
        if payload:
            enqueue(NOTIFICATIONS, actor.organisation_id, actor.membership_id, at.isoformat(), payload)


def write_batch(db: Session, command_id: UUID, organisation_id: int, actor_id: int, occurred_at: str, batch):
    now = utc_now()
    at = datetime.fromisoformat(occurred_at)
    for recipient, events in batch:
        notification_id = db.exec(
            insert(Notification).values(
                organisation_id=organisation_id, command_id=command_id, recipient_membership_id=recipient,
                actor_type="membership", actor_membership_id=actor_id, event_at=at, created_at=now, updated_at=now,
            ).on_conflict_do_nothing(
                index_elements=["organisation_id", "command_id", "recipient_membership_id"],
            ).returning(Notification.id)
        ).scalar_one_or_none()
        if notification_id is not None:
            db.add_all([
                NotificationEvent(
                    organisation_id=organisation_id, notification_id=notification_id, position=position,
                    created_at=now, updated_at=now, **event,
                )
                for position, event in enumerate(events, 1)
            ])
