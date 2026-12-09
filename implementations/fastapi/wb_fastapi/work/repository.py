from datetime import date

from sqlalchemy import and_, exists, func, literal_column, or_, update
from sqlalchemy.orm import joinedload, load_only
from sqlmodel import Session, select

from ..directory.auth import Access
from ..directory.repository import id_order
from ..models import Membership, User, WorkOrderCounter
from ..problems import Problem
from ..wire import BIGINT_MAX, ID
from .models import Customer, OPEN_ORDERS, Project, Task, WorkOrder


UPPER_ASCII = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
LOWER_ASCII = "abcdefghijklmnopqrstuvwxyz"
ASCII_FOLD = str.maketrans(UPPER_ASCII, LOWER_ASCII)
TASK_ORDER = (Task.position, id_order(Task))
PROJECT_CUSTOMER = joinedload(Project.customer).load_only(Customer.name, Customer.state)
ORDER_PROJECT = joinedload(WorkOrder.project).load_only(Project.name)
ORDER_OWNER = joinedload(WorkOrder.owner).joinedload(Membership.user).load_only(User.name)
TASK_ASSIGNEE = joinedload(Task.assignee).joinedload(Membership.user).load_only(User.name)


def literal_search(column, value: str):
    folded = func.translate(
        column, literal_column(f"'{UPPER_ASCII}'"), literal_column(f"'{LOWER_ASCII}'"),
    ).collate("C")
    return folded.contains(value.translate(ASCII_FOLD), autoescape=True)


def order_search(value: str):
    title_matches = literal_search(WorkOrder.title, value)
    if ID.fullmatch(value) and int(value) <= BIGINT_MAX:
        return or_(title_matches, WorkOrder.number == int(value))
    return title_matches


def assigned_order(membership_id: int):
    return exists().where(
        Task.organisation_id == WorkOrder.organisation_id,
        Task.work_order_id == WorkOrder.id,
        Task.assignee_membership_id == membership_id,
    ).correlate(WorkOrder)


def has_all_work(access: Access) -> bool:
    return "see_all_work" in access.permissions


def visible_orders(access: Access):
    organisation = WorkOrder.organisation_id == access.organisation_id
    if has_all_work(access):
        return organisation
    owned = select(WorkOrder.id).where(
        organisation,
        WorkOrder.owner_membership_id == access.membership_id,
    )
    assigned = select(Task.work_order_id).where(
        Task.organisation_id == access.organisation_id,
        Task.assignee_membership_id == access.membership_id,
    )
    return and_(organisation, WorkOrder.id.in_(owned.union(assigned)))


def visible_projects(access: Access):
    organisation = Project.organisation_id == access.organisation_id
    if has_all_work(access):
        return organisation
    return and_(organisation, exists().where(
        WorkOrder.project_id == Project.id,
        visible_orders(access),
    ))


def visible_customers(access: Access):
    organisation = Customer.organisation_id == access.organisation_id
    if has_all_work(access):
        return organisation
    return and_(organisation, exists().where(
        Project.customer_id == Customer.id,
        visible_projects(access),
    ))


def visible_tasks(access: Access):
    organisation = Task.organisation_id == access.organisation_id
    if has_all_work(access):
        return organisation
    return and_(organisation, exists().where(
        WorkOrder.id == Task.work_order_id,
        visible_orders(access),
    ))


def find(db: Session, model, identifier: int, visibility, *, load=(), lock=False):
    statement = select(model).where(model.id == identifier, visibility).options(*load)
    if lock:
        statement = statement.with_for_update(of=model, key_share=True).execution_options(populate_existing=True)
    record = db.exec(statement).one_or_none()
    if record is None:
        raise Problem("not_found")
    return record


def customer(db: Session, access: Access, identifier: int, *, lock=False) -> Customer:
    return find(db, Customer, identifier, visible_customers(access), lock=lock)


def project(db: Session, access: Access, identifier: int, *, lock=False) -> Project:
    return find(db, Project, identifier, visible_projects(access), load=(PROJECT_CUSTOMER,), lock=lock)


def order(db: Session, access: Access, identifier: int, *, lock=False) -> WorkOrder:
    record = find(db, WorkOrder, identifier, visible_orders(access), lock=lock)
    # An assignment can change while the lock query waits on the order.
    if lock and not order_is_visible(db, access, record):
        raise Problem("not_found")
    return record


def task(db: Session, access: Access, identifier: int) -> Task:
    return find(db, Task, identifier, visible_tasks(access))


def task_with_locked_order(db: Session, access: Access, identifier: int) -> tuple[Task, WorkOrder]:
    order_id = db.exec(select(Task.work_order_id).where(Task.id == identifier, visible_tasks(access))).one_or_none()
    if order_id is None:
        raise Problem("not_found")
    parent = order(db, access, order_id, lock=True)
    return task(db, access, identifier), parent


def order_is_visible(db: Session, access: Access, order: WorkOrder) -> bool:
    if has_all_work(access) or order.owner_membership_id == access.membership_id:
        return True
    return db.exec(select(select(Task.id).where(
        *order_tasks(order),
        Task.assignee_membership_id == access.membership_id,
    ).exists())).one()


def active_ancestors():
    return WorkOrder.project.has(and_(
        Project.state == "active",
        Project.customer.has(Customer.state == "active"),
    ))


def overdue(today: date):
    return and_(WorkOrder.due_date.is_not(None), WorkOrder.due_date < today, WorkOrder.state.in_(OPEN_ORDERS))


def order_tasks(order: WorkOrder):
    return (Task.organisation_id == order.organisation_id, Task.work_order_id == order.id)


def next_number(db: Session, organisation_id: int, now) -> int:
    return db.exec(
        update(WorkOrderCounter).where(WorkOrderCounter.organisation_id == organisation_id)
        .values(last_number=WorkOrderCounter.last_number + 1, updated_at=now)
        .returning(WorkOrderCounter.last_number)
    ).scalar_one()
