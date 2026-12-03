from django.db import transaction
from django.utils.timezone import now

from benchmark.problems import Problem, violation
from work.models import Task, WorkOrder, WorkOrderCounter

from .activity import membership_values, organisation_values, record_activity, role_values
from .authentication import hash_password
from .models import Membership, Organisation, Permission, Role, RolePermission, User, folded
from .permissions import require_delegable, require_grant
from .queries import active_actor, lock_email, lock_organisation, scoped_roles, visible
from .serializers import ASCII_LOWER, PERMISSIONS


STARTING_ROLES = {
    "Administrator": PERMISSIONS,
    "Manager": PERMISSIONS[3:],
    "Technician": ("be_assigned_tasks", "contribute"),
    "Viewer": ("see_all_work", "see_reports"),
}


def find_user(email):
    return User.objects.alias(normalised_email=folded("email")).filter(normalised_email=email).first()


def check_version(record, supplied):
    if record.version != supplied:
        raise Problem("stale_version")


def update_record(record, at, **values):
    changes = {field: value for field, value in values.items() if getattr(record, field) != value}
    if changes:
        for field, value in changes.items():
            setattr(record, field, value)
        record.version += 1
        record.updated_at = at
        record.save(update_fields=[*changes, "version", "updated_at"])
    return bool(changes)


def _assign_grants(role, names, catalogue, at):
    RolePermission.objects.bulk_create([
        RolePermission(
            organisation_id=role.organisation_id, role=role, permission_id=catalogue[name],
            created_at=at, updated_at=at,
        )
        for name in names
    ])
    role.permission_names = list(names)


def _new_role(organisation_id, name, names, catalogue, at, *, administrator=False):
    role = Role.objects.create(
        organisation_id=organisation_id, name=name, is_administrator=administrator, ever_held=administrator,
        created_at=at, updated_at=at,
    )
    _assign_grants(role, names, catalogue, at)
    return role


def _grant_catalogue():
    return dict(Permission.objects.values_list("name", "id"))


def _new_membership(role, user, email, at):
    member = Membership.objects.create(
        organisation_id=role.organisation_id, role=role, user=user,
        invited_email=None if user else email, state="active" if user else "invited",
        created_at=at, updated_at=at,
    )
    _mark_held(role)
    return member


def _mark_held(role):
    Role.objects.filter(organisation_id=role.organisation_id, id=role.id, ever_held=False).update(ever_held=True)


def _found_organisation(user, settings, at):
    organisation = Organisation.objects.create(**settings, created_at=at, updated_at=at)
    WorkOrderCounter.objects.create(organisation=organisation, last_number=0, created_at=at, updated_at=at)
    catalogue = _grant_catalogue()
    roles = [
        _new_role(organisation.id, name, grants, catalogue, at, administrator=name == "Administrator")
        for name, grants in STARTING_ROLES.items()
    ]
    member = _new_membership(roles[0], user, user.email, at)
    record_activity(member, "organisation", organisation.id, "created", at, after=organisation_values(organisation))
    for role in roles:
        record_activity(member, "role", role.id, "created", at, after=role_values(role))
    record_activity(member, "membership", member.id, "created", at, after=membership_values(member))


def register_user(*, name, email, password, organisation=None):
    # Do the expensive bcrypt work before taking any database locks.
    password_hash = hash_password(password)
    with transaction.atomic():
        lock_email(email)
        if find_user(email) is not None:
            raise Problem("duplicate_email")

        invitations = Membership.objects.filter(state="invited").alias(
            normalised_email=folded("invited_email"),
        ).filter(normalised_email=email)
        organisation_ids = list(invitations.order_by("organisation_id").values_list("organisation_id", flat=True))
        if bool(organisation_ids) == (organisation is not None):
            code = "invalid_combination" if organisation_ids else "required"
            raise Problem("validation_failed", [violation("body", "/organisation", code)])
        # Use the same organisation locks as role and membership edits. A
        # registration spanning several organisations always locks in ID order.
        if organisation_ids:
            list(Organisation.objects.filter(id__in=organisation_ids).order_by("id").select_for_update())
        at = now()
        user = User.objects.create(
            name=name, email=email, password_hash=password_hash, created_at=at, updated_at=at,
        )
        if organisation is not None:
            _found_organisation(user, organisation, at)
        else:
            for member in invitations.order_by("organisation_id"):
                before = membership_values(member)
                update_record(member, at, user=user, invited_email=None, state="active")
                record_activity(member, "membership", member.id, "activated", at,
                                before=before, after=membership_values(member))
    return user


def change_organisation(actor, organisation, *, version, **changes):
    check_version(organisation, version)
    before = organisation_values(organisation)
    at = now()
    if update_record(organisation, at, **changes):
        record_activity(actor, "organisation", organisation.id, "updated", at,
                        before=before, after=organisation_values(organisation))


@transaction.atomic
def add_membership(actor, *, email, role_id):
    organisation_id = actor.organisation_id
    lock_email(email)
    lock_organisation(organisation_id)
    actor = active_actor(organisation_id, actor.user_id)
    require_grant(actor, "manage_memberships")
    role = visible(scoped_roles(organisation_id).filter(id=role_id))
    require_delegable(actor, role.permission_names)

    user = find_user(email)
    members = Membership.objects.filter(organisation_id=organisation_id)
    linked = user is not None and members.filter(user_id=user.id).exists()
    invited = members.filter(state="invited").alias(normalised_email=folded("invited_email"))
    if linked or invited.filter(normalised_email=email).exists():
        raise Problem("duplicate_membership")
    at = now()
    member = _new_membership(role, user, email, at)
    record_activity(actor, "membership", member.id, "created", at, after=membership_values(member))
    return member


def _has_unfinished_work(member):
    return (
        Task.objects.filter(
            organisation_id=member.organisation_id, assignee_membership_id=member.id,
            state__in=("to_do", "in_progress", "blocked"),
        ).exists()
        or WorkOrder.objects.filter(
            organisation_id=member.organisation_id, owner_membership_id=member.id,
        ).exclude(state__in=("closed", "cancelled")).exists()
    )


def change_membership(actor, member, *, version, role_id=None, state=None):
    organisation_id = actor.organisation_id
    next_role = member.role
    if role_id is not None and role_id != member.role_id:
        next_role = visible(scoped_roles(organisation_id).filter(id=role_id))
        require_delegable(actor, next_role.permission_names)

    check_version(member, version)
    if state is not None and member.state == "invited":
        raise Problem("lifecycle_conflict")
    next_state = state if state is not None else member.state
    action = "updated"
    if member.state == "active" and next_state == "suspended":
        if _has_unfinished_work(member):
            raise Problem("lifecycle_conflict")
        action = "suspended"
    elif member.state == "suspended" and next_state == "active":
        action = "resumed"

    if member.state == "active" and member.role.is_administrator and (
        next_state != "active" or not next_role.is_administrator
    ):
        if not Membership.objects.filter(
            organisation_id=organisation_id, state="active", role_id=member.role_id,
        ).exclude(id=member.id).exists():
            raise Problem("last_administrator")

    before = membership_values(member)
    at = now()
    if update_record(member, at, role=next_role, state=next_state):
        if str(next_role.id) != before["roleId"]:
            _mark_held(next_role)
        record_activity(actor, "membership", member.id, action, at,
                        before=before, after=membership_values(member))


def _check_role_name(organisation_id, name, *, except_id=None):
    matches = Role.objects.filter(organisation_id=organisation_id).alias(normalised_name=folded("name"))
    if matches.filter(normalised_name=name.translate(ASCII_LOWER)).exclude(id=except_id).exists():
        raise Problem("duplicate_name")


def add_role(actor, *, name, permissions):
    require_delegable(actor, permissions)
    _check_role_name(actor.organisation_id, name)
    at = now()
    role = _new_role(actor.organisation_id, name, permissions, _grant_catalogue(), at)
    record_activity(actor, "role", role.id, "created", at, after=role_values(role))
    return role


def change_role(actor, role, *, version, name=None, permissions=None):
    if permissions is not None:
        require_delegable(actor, permissions)
    check_version(role, version)
    if role.is_administrator:
        raise Problem("lifecycle_conflict")
    if name is not None and role.name != name:
        _check_role_name(role.organisation_id, name, except_id=role.id)

    name = role.name if name is None else name
    grants_changed = permissions is not None and role.permission_names != permissions
    if role.name == name and not grants_changed:
        return
    before = role_values(role)
    at = now()
    role.name, role.updated_at = name, at
    role.version += 1
    role.save(update_fields=["name", "updated_at", "version"])
    if grants_changed:
        RolePermission.objects.filter(organisation_id=role.organisation_id, role_id=role.id).delete()
        _assign_grants(role, permissions, _grant_catalogue(), at)
    record_activity(actor, "role", role.id, "updated", at, before=before, after=role_values(role))


def remove_role(actor, role, *, version):
    check_version(role, version)
    if role.is_administrator or role.ever_held:
        raise Problem("lifecycle_conflict")
    record_activity(actor, "role", role.id, "deleted", now(), before=role_values(role))
    role.delete()
