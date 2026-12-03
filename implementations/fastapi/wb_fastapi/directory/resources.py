from ..models import Membership, Organisation, Record, Role, User, VersionedRecord
from ..wire import instant


def record_fields(record: Record) -> dict:
    return {"id": str(record.id), "createdAt": instant(record.created_at), "updatedAt": instant(record.updated_at)}


def versioned_fields(record: VersionedRecord) -> dict:
    return record_fields(record) | {"version": record.version}


def reference(record: Record) -> dict:
    return {"id": str(record.id), "name": record.name}


def user_resource(user: User) -> dict:
    return record_fields(user) | {"name": user.name, "email": user.email.strip(" ").lower()}


def organisation_values(organisation: Organisation) -> dict:
    return {"name": organisation.name, "currency": organisation.currency, "timeZone": organisation.time_zone}


def organisation_resource(organisation: Organisation) -> dict:
    return versioned_fields(organisation) | organisation_values(organisation)


def membership_values(member: Membership, user: User | None) -> dict:
    email = user.email if user else member.invited_email
    return {
        "userId": str(user.id) if user else None,
        "name": user.name if user else None,
        "email": email.strip(" ").lower(),
        "roleId": str(member.role_id),
        "state": member.state,
    }


def membership_resource(member: Membership, user: User | None, role: Role, *, show_email: bool = False) -> dict:
    values = membership_values(member, user)
    del values["roleId"]
    if not show_email:
        del values["email"]
    return versioned_fields(member) | values | {"role": reference(role)}


def role_values(role: Role, permissions: list) -> dict:
    return {"name": role.name, "permissions": permissions}


def role_resource(role: Role, permissions: list) -> dict:
    return versioned_fields(role) | role_values(role, permissions)


def page_resource(items: list, total: int, offset: int, limit: int) -> dict:
    return {"items": items, "offset": offset, "limit": limit, "total": total}
