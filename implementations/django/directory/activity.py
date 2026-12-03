from .models import ActivityRecord


def organisation_values(organisation):
    return {"name": organisation.name, "currency": organisation.currency, "timeZone": organisation.time_zone}


def membership_values(member):
    return {
        "userId": str(member.user_id) if member.user_id else None,
        "name": member.user.name if member.user_id else None,
        "email": member.email,
        "roleId": str(member.role_id),
        "state": member.state,
    }


def role_values(role):
    return {"name": role.name, "permissions": role.permission_names}


def record_activity(actor, kind, record_id, action, at, *, before=None, after=None):
    if before is not None and after is not None:
        changed = [name for name in after if before[name] != after[name]]
        if not changed:
            return
        before, after = ({name: values[name] for name in changed} for values in (before, after))
    append_activity(actor, kind, record_id, action, at, before=before, after=after)


def append_activity(
    actor, kind, record_id, action, at, *, before=None, after=None,
    parent_type=None, parent_id=None, work_order_id=None,
):
    ActivityRecord.objects.create(
        organisation_id=actor.organisation_id, actor_membership_id=actor.id,
        record_type=kind, record_id=record_id, action=action,
        parent_type=parent_type, parent_id=parent_id, work_order_id=work_order_id,
        before_values=before, after_values=after,
        occurred_at=at, created_at=at, updated_at=at,
    )
