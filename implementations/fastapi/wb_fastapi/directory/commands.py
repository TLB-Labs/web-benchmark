from datetime import datetime

import bcrypt
from sqlmodel import Session

from ..clock import utc_now
from ..models import ActivityRecord, Membership, Organisation, Role, User, WorkOrderCounter
from ..problems import FieldError, Problem
from . import repository as repo
from .auth import Access, current_access
from .resources import membership_values, organisation_values, role_values
from .schemas import (
    PERMISSION_ORDER, MembershipCreate, MembershipPatch, OrganisationPatch, Registration, RoleCreate, RolePatch,
)


STARTING_ROLES = (
    ("Administrator", list(PERMISSION_ORDER)),
    ("Manager", list(PERMISSION_ORDER[3:])),
    ("Technician", ["be_assigned_tasks", "contribute"]),
    ("Viewer", ["see_all_work", "see_reports"]),
)


def append_activity(
    db: Session, actor: Membership | Access, now: datetime, record_type: str, record_id: int,
    action: str, before: dict | None = None, after: dict | None = None, *,
    parent_type: str | None = None, parent_id: int | None = None, work_order_id: int | None = None,
    redact_changes: bool = False,
) -> None:
    if redact_changes:
        before = after = {}
    elif before is not None and after is not None:
        changed = [key for key in before if before[key] != after[key]]
        if not changed:
            return
        before, after = ({key: values[key] for key in changed} for values in (before, after))
    db.add(ActivityRecord(
        organisation_id=actor.organisation_id,
        actor_membership_id=actor.membership_id if isinstance(actor, Access) else actor.id,
        record_type=record_type, record_id=record_id, action=action,
        before_values=before, after_values=after,
        parent_type=parent_type, parent_id=parent_id, work_order_id=work_order_id,
        occurred_at=now, created_at=now, updated_at=now,
    ))


def check_version(record, version: int) -> None:
    if record.version != version:
        raise Problem("stale_version")


def touch(record, now: datetime) -> None:
    record.version += 1
    record.updated_at = now


def insert_role(db: Session, organisation_id: int, name: str, grants, now, *, administrator=False) -> Role:
    role = Role(organisation_id=organisation_id, name=name, is_administrator=administrator,
                ever_held=administrator, created_at=now, updated_at=now)
    db.add(role)
    db.flush()
    repo.replace_grants(db, role, (), grants, now)
    return role


def establish_organisation(db: Session, user: User, settings, now: datetime) -> None:
    organisation = Organisation(**settings.model_dump(), created_at=now, updated_at=now)
    db.add(organisation)
    db.flush()
    db.add(WorkOrderCounter(organisation_id=organisation.id, created_at=now, updated_at=now))

    roles = [
        (insert_role(db, organisation.id, name, grants, now, administrator=index == 0), grants)
        for index, (name, grants) in enumerate(STARTING_ROLES)
    ]
    member = Membership(organisation_id=organisation.id, role_id=roles[0][0].id, user_id=user.id,
                        state="active", created_at=now, updated_at=now)
    db.add(member)
    db.flush()

    append_activity(db, member, now, "organisation", organisation.id, "created", after=organisation_values(organisation))
    for role, grants in roles:
        append_activity(db, member, now, "role", role.id, "created", after=role_values(role, grants))
    append_activity(db, member, now, "membership", member.id, "created", after=membership_values(member, user))


def register_user(db: Session, registration: Registration) -> User:
    password_hash = bcrypt.hashpw(registration.password.get_secret_value().encode("utf-8"), bcrypt.gensalt(rounds=12))
    repo.lock_email(db, registration.email)
    if repo.user_by_email(db, registration.email) is not None:
        raise Problem("duplicate_email")

    invites = repo.invitations(db, registration.email)
    if bool(invites) == (registration.organisation is not None):
        detail = "Omit organisation settings when accepting invitations." if invites else "Supply organisation settings."
        raise Problem("validation_failed", FieldError("body", "/organisation", "invalid_combination", detail))
    for invite in invites:
        repo.organisation(db, invite.organisation_id, lock=True)

    now = utc_now()
    user = User(name=registration.name, email=registration.email, password_hash=password_hash.decode("ascii"),
                created_at=now, updated_at=now)
    db.add(user)
    db.flush()
    if registration.organisation is not None:
        establish_organisation(db, user, registration.organisation, now)
    else:
        for invite in invites:
            # Re-read the role after taking the organisation lock, since an
            # Administrator can re-role an invitation while registration waits.
            db.refresh(invite)
            before = membership_values(invite, None)
            invite.user_id, invite.invited_email, invite.state = user.id, None, "active"
            touch(invite, now)
            append_activity(db, invite, now, "membership", invite.id, "activated", before, membership_values(invite, user))
    db.commit()
    return user


def lock_access(db: Session, access: Access, *, shared: bool = False) -> tuple[Organisation, Access]:
    organisation = repo.organisation(db, access.organisation_id, lock=True, shared=shared)
    return organisation, current_access(db, access.organisation_id, access.user_id)


def patch_organisation(db: Session, access: Access, organisation: Organisation, patch: OrganisationPatch) -> None:
    check_version(organisation, patch.version)
    before = organisation_values(organisation)
    for field, value in patch.model_dump(exclude={"version"}, exclude_unset=True).items():
        setattr(organisation, field, value)
    after = organisation_values(organisation)
    if before != after:
        now = utc_now()
        touch(organisation, now)
        append_activity(db, access, now, "organisation", organisation.id, "updated", before, after)
    db.commit()


def add_membership(db: Session, access: Access, data: MembershipCreate) -> tuple[Membership, User | None, Role]:
    repo.lock_email(db, data.email)
    _, access = lock_access(db, access)
    access.require("manage_memberships")
    role = repo.role(db, access.organisation_id, int(data.role_id))
    access.require_grants(repo.grants(db, access.organisation_id, role.id))
    user = repo.user_by_email(db, data.email)
    if repo.email_has_membership(db, access.organisation_id, data.email, user.id if user else None):
        raise Problem("duplicate_membership")

    now = utc_now()
    role.ever_held = True
    member = Membership(
        organisation_id=access.organisation_id, role_id=role.id,
        user_id=user.id if user else None, invited_email=None if user else data.email,
        state="active" if user else "invited", created_at=now, updated_at=now,
    )
    db.add(member)
    db.flush()
    append_activity(db, access, now, "membership", member.id, "created", after=membership_values(member, user))
    db.commit()
    return member, user, role


def patch_membership(
    db: Session, access: Access, member: Membership, current_role: Role, patch: MembershipPatch,
) -> tuple[Role, Access | None]:
    proposed = current_role
    if patch.role_id is not None and int(patch.role_id) != current_role.id:
        proposed = repo.role(db, access.organisation_id, int(patch.role_id))
        access.require_grants(repo.grants(db, access.organisation_id, proposed.id))
    check_version(member, patch.version)
    state = patch.state or member.state
    if member.state == "invited" and patch.state is not None:
        raise Problem("lifecycle_conflict")
    if member.state == "active" and state == "suspended" and repo.has_unfinished_work(db, member):
        raise Problem("lifecycle_conflict")
    if (member.state == "active" and current_role.is_administrator
            and (state != "active" or not proposed.is_administrator)
            and not repo.has_another_administrator(db, member)):
        raise Problem("last_administrator")

    if member.role_id == proposed.id and state == member.state:
        db.commit()
        return proposed, access

    now = utc_now()
    before = membership_values(member, member.user)
    action = "updated" if state == member.state else ("suspended" if state == "suspended" else "resumed")
    member.role_id, member.state = proposed.id, state
    proposed.ever_held = True
    touch(member, now)
    append_activity(db, access, now, "membership", member.id, action, before, membership_values(member, member.user))

    db.flush()
    if member.id == access.membership_id:
        access = current_access(db, member.organisation_id, access.user_id) if state == "active" else None
    db.commit()
    return proposed, access


def create_role(db: Session, access: Access, data: RoleCreate) -> Role:
    access.require_grants(data.permissions)
    if repo.role_name_taken(db, access.organisation_id, data.name):
        raise Problem("duplicate_name")
    now = utc_now()
    role = insert_role(db, access.organisation_id, data.name, data.permissions, now)
    append_activity(db, access, now, "role", role.id, "created", after=role_values(role, data.permissions))
    db.commit()
    return role


def patch_role(db: Session, access: Access, role: Role, previous: list, patch: RolePatch) -> list:
    proposed = previous if patch.permissions is None else patch.permissions
    access.require_grants(proposed)
    check_version(role, patch.version)
    if role.is_administrator:
        raise Problem("lifecycle_conflict")
    name = role.name if patch.name is None else patch.name
    if name != role.name and repo.role_name_taken(db, access.organisation_id, name, except_id=role.id):
        raise Problem("duplicate_name")

    before = role_values(role, previous)
    role.name = name
    after = role_values(role, proposed)
    if before != after:
        now = utc_now()
        touch(role, now)
        repo.replace_grants(db, role, previous, proposed, now)
        append_activity(db, access, now, "role", role.id, "updated", before, after)
    db.commit()
    return proposed


def delete_role(db: Session, access: Access, role: Role, grants: list, version: int) -> None:
    check_version(role, version)
    if role.is_administrator or role.ever_held:
        raise Problem("lifecycle_conflict")
    append_activity(db, access, utc_now(), "role", role.id, "deleted", before=role_values(role, grants))
    db.delete(role)
    db.commit()
