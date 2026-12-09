from collections import defaultdict
from collections.abc import Sequence

from sqlalchemy import Text, cast, delete, exists, func, or_, text, tuple_
from sqlalchemy.orm import joinedload
from sqlmodel import Session, select

from ..models import Membership, Organisation, Permission, Role, RolePermission, User
from ..problems import Problem
from .schemas import PermissionName
from ..work.models import Task, WorkOrder


def normalised(column):
    return func.lower(func.btrim(column).collate("C"))


def user_by_email(db: Session, email: str) -> User | None:
    return db.exec(select(User).where(normalised(User.email) == email)).one_or_none()


def lock_email(db: Session, email: str) -> None:
    # All invitation and registration paths take this lock before any
    # organisation locks, including when there is no user or invitation yet.
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:email, 0))"),
        {"email": email},
    )


def organisation(db: Session, organisation_id: int, *, lock: bool = False, shared: bool = False) -> Organisation:
    statement = select(Organisation).where(Organisation.id == organisation_id)
    if lock:
        statement = statement.with_for_update(read=shared).execution_options(populate_existing=True)
    result = db.exec(statement).one_or_none()
    if result is None:
        raise Problem("not_found")
    return result


def invitations(db: Session, email: str) -> Sequence[Membership]:
    return db.exec(
        select(Membership)
        .where(Membership.state == "invited", normalised(Membership.invited_email) == email)
        .order_by(Membership.organisation_id)
    ).all()


def role(db: Session, organisation_id: int, role_id: int) -> Role:
    result = db.exec(select(Role).where(Role.organisation_id == organisation_id, Role.id == role_id)).one_or_none()
    if result is None:
        raise Problem("not_found")
    return result


def membership(db: Session, organisation_id: int, membership_id: int) -> Membership:
    result = db.exec(
        select(Membership).where(Membership.organisation_id == organisation_id, Membership.id == membership_id)
        .options(joinedload(Membership.user))
        .with_for_update(of=Membership)
    ).one_or_none()
    if result is None:
        raise Problem("not_found")
    return result


def active_membership(db: Session, organisation_id: int, user_id: int):
    return db.exec(
        select(Membership.id, Membership.role_id).where(
            Membership.organisation_id == organisation_id,
            Membership.user_id == user_id,
            Membership.state == "active",
        )
    ).one_or_none()


def grants_by_role(db: Session, keys: Sequence[tuple[int, int]]) -> dict[tuple[int, int], list[PermissionName]]:
    grants = defaultdict(list)
    if keys:
        statement = (
            select(RolePermission.organisation_id, RolePermission.role_id, Permission.name)
            .join(Permission, Permission.id == RolePermission.permission_id)
            .where(tuple_(RolePermission.organisation_id, RolePermission.role_id).in_(list(dict.fromkeys(keys))))
            .order_by(Permission.id)
        )
        for organisation_id, role_id, name in db.exec(statement):
            grants[organisation_id, role_id].append(name)
    return grants


def grants(db: Session, organisation_id: int, role_id: int) -> list[PermissionName]:
    return grants_by_role(db, [(organisation_id, role_id)])[organisation_id, role_id]


def replace_grants(db: Session, role: Role, previous, proposed, now) -> None:
    removed = set(previous) - set(proposed)
    added = set(proposed) - set(previous)
    if removed:
        db.execute(delete(RolePermission).where(
            RolePermission.organisation_id == role.organisation_id,
            RolePermission.role_id == role.id,
            RolePermission.permission_id.in_(select(Permission.id).where(Permission.name.in_(removed))),
        ))
    if added:
        ids = db.exec(select(Permission.id).where(Permission.name.in_(added)).order_by(Permission.id))
        db.add_all([
            RolePermission(organisation_id=role.organisation_id, role_id=role.id,
                           permission_id=permission_id, created_at=now, updated_at=now)
            for permission_id in ids
        ])


def role_name_taken(db: Session, organisation_id: int, name: str, *, except_id: int | None = None) -> bool:
    expression = exists().where(
        Role.organisation_id == organisation_id,
        normalised(Role.name) == normalised(name),
    )
    if except_id is not None:
        expression = expression.where(Role.id != except_id)
    return db.exec(select(expression)).one()


def email_has_membership(db: Session, organisation_id: int, email: str, user_id: int | None) -> bool:
    invited = (Membership.state == "invited") & (normalised(Membership.invited_email) == email)
    predicate = invited if user_id is None else or_(invited, Membership.user_id == user_id)
    return db.exec(select(exists().where(Membership.organisation_id == organisation_id, predicate))).one()


def has_another_administrator(db: Session, member: Membership) -> bool:
    statement = (
        select(Membership.id).join(Role, (Membership.role_id == Role.id) &
                                   (Membership.organisation_id == Role.organisation_id))
        .where(
            Membership.organisation_id == member.organisation_id,
            Membership.id != member.id, Membership.state == "active", Role.is_administrator.is_(True),
        )
    )
    return db.exec(select(statement.exists())).one()


def has_unfinished_work(db: Session, member: Membership) -> bool:
    assignments = exists().where(
        Task.organisation_id == member.organisation_id, Task.assignee_membership_id == member.id,
        Task.state.in_(("to_do", "in_progress", "blocked")),
    )
    ownership = exists().where(
        WorkOrder.organisation_id == member.organisation_id, WorkOrder.owner_membership_id == member.id,
        WorkOrder.state.not_in(("closed", "cancelled")),
    )
    return db.exec(select(or_(assignments, ownership))).one()


def id_order(model):
    return cast(model.id, Text).collate("C")


def page(db: Session, model, filters, offset: int, limit: int, *, load=(), order=()):
    order = order or (model.created_at.desc(), id_order(model))
    total = db.exec(select(func.count()).select_from(model).where(*filters)).one()
    items = db.exec(
        select(model).where(*filters).options(*load)
        .order_by(*order)
        .offset(offset).limit(limit)
    ).all()
    return items, total
