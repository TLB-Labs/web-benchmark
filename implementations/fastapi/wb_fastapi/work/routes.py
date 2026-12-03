from typing import get_args

from fastapi import APIRouter, Request, Response
from pydantic_core import PydanticCustomError

from ..db import Database
from ..directory.auth import Access, OrganisationAccess
from ..directory.commands import lock_access
from ..directory.repository import organisation, page
from ..directory.resources import page_resource
from ..directory.routes import ORGANISATION
from ..directory.schemas import bigint_id, required_name
from ..problems import Problem
from ..wire import Body, INTEGER_MAX, PAGE_PARAMETERS, Parameter, path_id, query, query_choice, query_integer, validate_object
from . import commands, repository as repo, resources
from .models import Customer, ORDER_STATES, PRIORITIES, Project, Task, WorkOrder
from .schemas import (
    CustomerCreate, CustomerPatch, ORDER_TRANSITIONS, OrderCreate, OrderPatch, OrderTransition,
    ProjectCreate, ProjectPatch, TASK_TRANSITIONS, TaskAction, TaskCreate, TaskPatch, TaskTransition,
)


router = APIRouter(prefix=ORGANISATION)
ARCHIVE_PAGE = PAGE_PARAMETERS | {"state": Parameter(query_choice("active", "archived", "all"), default="active")}
ORDER_PERMISSIONS = {
    "approve": "approve_work_orders",
    "sign_off": "sign_off_work_orders",
    "refuse_sign_off": "sign_off_work_orders",
    "cancel": "manage_work_orders",
}


def query_id(value: str) -> int:
    try:
        return int(bigint_id(value))
    except PydanticCustomError as error:
        raise ValueError(error.type) from None


def search_text(value: str) -> str:
    try:
        return required_name(100)(value)
    except PydanticCustomError as error:
        raise ValueError(error.type) from None


def boolean(value: str) -> bool:
    return query_choice("true", "false")(value) == "true"


ORDER_PAGE = PAGE_PARAMETERS | {
    "q": Parameter(search_text), "projectId": Parameter(query_id),
    "state": Parameter(query_choice(*ORDER_STATES)), "priority": Parameter(query_choice(*PRIORITIES)),
    "ownerId": Parameter(query_id), "assigneeId": Parameter(query_id),
    "overdue": Parameter(boolean), "includeArchived": Parameter(boolean, default=False),
}


def visible_create(response: Response, access: Access, collection: str, identifier: int, detail: dict | None):
    if detail is None:
        return Response(status_code=201)
    response.headers["Location"] = f"/organisations/{access.organisation_id}/{collection}/{identifier}"
    return detail


def authorise_management(access: Access, order: WorkOrder) -> None:
    if order.owner_membership_id != access.membership_id:
        access.require("manage_work_orders")


def authorise_order_action(access: Access, order: WorkOrder, action: str) -> None:
    if action == "complete":
        authorise_management(access, order)
    elif action in ORDER_PERMISSIONS:
        access.require(ORDER_PERMISSIONS[action])


def authorise_task_action(access: Access, order: WorkOrder, task: Task, action: str) -> None:
    if action not in get_args(TaskAction):
        return
    if action == "cancel" or task.assignee_membership_id != access.membership_id:
        authorise_management(access, order)


def transition_body(request: Request, body: Body, base, variants, authorise):
    try:
        value = body.decode()
    except Problem:
        query(request)
        body.check_media_type()
        raise
    action = value.get("action") if isinstance(value, dict) else None
    model = base
    if isinstance(action, str):
        authorise(action)
        model = variants.get(action, base)
    query(request)
    body.check_media_type()
    return validate_object(model, value)


@router.get("/customers", operation_id="listCustomers")
def list_customers(request: Request, db: Database, access: OrganisationAccess):
    parameters = query(request, **ARCHIVE_PAGE, q=Parameter(search_text))
    state, search = parameters.pop("state"), parameters.pop("q")
    filters = [repo.visible_customers(access)]
    if state != "all":
        filters.append(Customer.state == state)
    if search is not None:
        filters.append(repo.literal_search(Customer.name, search))
    customers, total = page(db, Customer, filters, **parameters)
    return page_resource([resources.customer_summary(customer) for customer in customers], total, **parameters)


@router.post("/customers", status_code=201, operation_id="createCustomer")
def create_customer(request: Request, response: Response, body: Body, db: Database, access: OrganisationAccess):
    _, access = lock_access(db, access)
    access.require("manage_customers")
    query(request)
    data = body.validate(CustomerCreate)
    command = commands.WorkCommand(db, access)
    customer = command.insert(Customer, data.model_dump(), resources.customer_values)
    detail = resources.customer_detail(customer) if repo.has_all_work(access) else None
    db.commit()
    return visible_create(response, access, "customers", customer.id, detail)


@router.get("/customers/{customerId}", operation_id="getCustomer")
def get_customer(customerId: str, request: Request, db: Database, access: OrganisationAccess):
    customer = repo.customer(db, access, path_id(customerId, "customerId"))
    query(request)
    return resources.customer_detail(customer)


@router.patch("/customers/{customerId}", operation_id="updateCustomer")
def update_customer(customerId: str, request: Request, body: Body, db: Database, access: OrganisationAccess):
    _, access = lock_access(db, access)
    customer = repo.customer(db, access, path_id(customerId, "customerId"), lock=True)
    access.require("manage_customers")
    query(request)
    commands.update_customer(commands.WorkCommand(db, access), customer, body.validate(CustomerPatch))
    db.commit()
    return resources.customer_detail(customer)


@router.get("/projects", operation_id="listProjects")
def list_projects(request: Request, db: Database, access: OrganisationAccess):
    parameters = query(request, **ARCHIVE_PAGE, customerId=Parameter(query_id))
    state, customer_id = parameters.pop("state"), parameters.pop("customerId")
    filters = [repo.visible_projects(access)]
    if state != "all":
        filters.append(Project.state == state)
    if customer_id is not None:
        filters.append(Project.customer_id == customer_id)
    projects, total = page(db, Project, filters, **parameters, load=(repo.PROJECT_CUSTOMER,))
    return page_resource([resources.project_summary(project) for project in projects], total, **parameters)


@router.post("/projects", status_code=201, operation_id="createProject")
def create_project(request: Request, response: Response, body: Body, db: Database, access: OrganisationAccess):
    _, access = lock_access(db, access)
    access.require("manage_projects")
    query(request)
    command = commands.WorkCommand(db, access)
    project = commands.create_project(command, body.validate(ProjectCreate))
    detail = resources.project_detail(db, project, access) if repo.has_all_work(access) else None
    db.commit()
    return visible_create(response, access, "projects", project.id, detail)


@router.get("/projects/{projectId}", operation_id="getProject")
def get_project(projectId: str, request: Request, db: Database, access: OrganisationAccess):
    project = repo.project(db, access, path_id(projectId, "projectId"))
    query(request)
    return resources.project_detail(db, project, access)


@router.patch("/projects/{projectId}", operation_id="updateProject")
def update_project(projectId: str, request: Request, body: Body, db: Database, access: OrganisationAccess):
    _, access = lock_access(db, access)
    project = repo.project(db, access, path_id(projectId, "projectId"), lock=True)
    access.require("manage_projects")
    query(request)
    commands.update_project(commands.WorkCommand(db, access), project, body.validate(ProjectPatch))
    detail = resources.project_detail(db, project, access)
    db.commit()
    return detail


@router.get("/work-orders", operation_id="listWorkOrders")
def list_work_orders(request: Request, db: Database, access: OrganisationAccess):
    parameters = query(request, **ORDER_PAGE)
    filters = [repo.visible_orders(access)]
    for name, column in (
        ("projectId", WorkOrder.project_id), ("ownerId", WorkOrder.owner_membership_id),
        ("state", WorkOrder.state), ("priority", WorkOrder.priority),
    ):
        value = parameters.pop(name)
        if value is not None:
            filters.append(column == value)
    assignee_id = parameters.pop("assigneeId")
    if assignee_id is not None:
        filters.append(repo.assigned_order(assignee_id))
    if not parameters.pop("includeArchived"):
        filters.append(repo.active_ancestors())
    time_zone = organisation(db, access.organisation_id).time_zone
    today = resources.local_today(time_zone)
    overdue = parameters.pop("overdue")
    if overdue is not None:
        predicate = repo.overdue(today)
        filters.append(predicate if overdue else ~predicate)
    search = parameters.pop("q")
    if search is not None:
        filters.append(repo.order_search(search))
    orders, total = page(db, WorkOrder, filters, **parameters, order=(WorkOrder.number.desc(),),
                         load=(repo.ORDER_PROJECT, repo.ORDER_OWNER))
    return page_resource([resources.order_summary(order, today) for order in orders], total, **parameters)


@router.post("/work-orders", status_code=201, operation_id="createWorkOrder")
def create_work_order(request: Request, response: Response, body: Body, db: Database, access: OrganisationAccess):
    org, access = lock_access(db, access)
    access.require("manage_work_orders")
    query(request)
    order = commands.create_order(commands.WorkCommand(db, access), body.validate(OrderCreate))
    visible = repo.has_all_work(access) or access.membership_id == order.owner_membership_id
    detail = resources.order_detail(db, order, resources.local_today(org.time_zone)) if visible else None
    db.commit()
    return visible_create(response, access, "work-orders", order.id, detail)


@router.get("/work-orders/{workOrderId}", operation_id="getWorkOrder")
def get_work_order(workOrderId: str, request: Request, db: Database, access: OrganisationAccess):
    order = repo.order(db, access, path_id(workOrderId, "workOrderId"))
    query(request)
    time_zone = organisation(db, access.organisation_id).time_zone
    return resources.order_detail(db, order, resources.local_today(time_zone))


@router.patch("/work-orders/{workOrderId}", operation_id="updateWorkOrder")
def update_work_order(workOrderId: str, request: Request, body: Body, db: Database, access: OrganisationAccess):
    org, access = lock_access(db, access)
    order = repo.order(db, access, path_id(workOrderId, "workOrderId"))
    authorise_management(access, order)
    query(request)
    commands.update_order(commands.WorkCommand(db, access), order, body.validate(OrderPatch))
    detail = None
    if repo.order_is_visible(db, access, order):
        detail = resources.order_detail(db, order, resources.local_today(org.time_zone))
    db.commit()
    # Assignment delivery can be scheduled after this commit.
    return detail if detail is not None else Response(status_code=204)


@router.post("/work-orders/{workOrderId}/transitions", operation_id="transitionWorkOrder")
def transition_work_order(workOrderId: str, request: Request, body: Body, db: Database, access: OrganisationAccess):
    org, access = lock_access(db, access)
    order = repo.order(db, access, path_id(workOrderId, "workOrderId"))
    data = transition_body(request, body, OrderTransition, ORDER_TRANSITIONS,
                           lambda action: authorise_order_action(access, order, action))
    commands.transition_order(commands.WorkCommand(db, access), order, data)
    detail = resources.order_detail(db, order, resources.local_today(org.time_zone))
    db.commit()
    # Work order transition delivery can be scheduled after this commit.
    return detail


@router.get("/work-orders/{workOrderId}/tasks", operation_id="listTasks")
def list_tasks(workOrderId: str, request: Request, db: Database, access: OrganisationAccess):
    order = repo.order(db, access, path_id(workOrderId, "workOrderId"))
    parameters = query(request, **PAGE_PARAMETERS)
    tasks, total = page(db, Task, repo.order_tasks(order), **parameters, order=repo.TASK_ORDER,
                        load=(repo.TASK_ASSIGNEE,))
    return page_resource([resources.task_detail(task) for task in tasks], total, **parameters)


@router.post("/work-orders/{workOrderId}/tasks", status_code=201, operation_id="createTask")
def create_task(workOrderId: str, request: Request, response: Response, body: Body, db: Database,
                access: OrganisationAccess):
    _, access = lock_access(db, access)
    order = repo.order(db, access, path_id(workOrderId, "workOrderId"))
    authorise_management(access, order)
    query(request)
    task = commands.create_task(commands.WorkCommand(db, access), order, body.validate(TaskCreate))
    detail = resources.load_task_detail(db, task)
    db.commit()
    # Assignment delivery can be scheduled after this commit.
    return visible_create(response, access, "tasks", task.id, detail)


@router.get("/tasks/{taskId}", operation_id="getTask")
def get_task(taskId: str, request: Request, db: Database, access: OrganisationAccess):
    task = repo.task(db, access, path_id(taskId, "taskId"))
    query(request)
    return resources.load_task_detail(db, task)


@router.patch("/tasks/{taskId}", operation_id="updateTask")
def update_task(taskId: str, request: Request, body: Body, db: Database, access: OrganisationAccess):
    _, access = lock_access(db, access)
    task = repo.task(db, access, path_id(taskId, "taskId"))
    order = repo.order(db, access, task.work_order_id)
    authorise_management(access, order)
    query(request)
    commands.update_task(commands.WorkCommand(db, access), order, task, body.validate(TaskPatch))
    detail = resources.load_task_detail(db, task) if repo.order_is_visible(db, access, order) else None
    db.commit()
    # Assignment delivery can be scheduled after this commit.
    return detail if detail is not None else Response(status_code=204)


@router.delete("/tasks/{taskId}", status_code=204, operation_id="deleteTask")
def delete_task(taskId: str, request: Request, db: Database, access: OrganisationAccess):
    _, access = lock_access(db, access)
    task = repo.task(db, access, path_id(taskId, "taskId"))
    order = repo.order(db, access, task.work_order_id)
    authorise_management(access, order)
    parameters = query(request, version=Parameter(query_integer(1, INTEGER_MAX), required=True))
    commands.delete_task(commands.WorkCommand(db, access), order, task, parameters["version"])
    db.commit()
    # Attachment object deletion can be scheduled after this commit.
    return Response(status_code=204)


@router.post("/tasks/{taskId}/transitions", operation_id="transitionTask")
def transition_task(taskId: str, request: Request, body: Body, db: Database, access: OrganisationAccess):
    _, access = lock_access(db, access)
    task = repo.task(db, access, path_id(taskId, "taskId"))
    order = repo.order(db, access, task.work_order_id)
    data = transition_body(request, body, TaskTransition, TASK_TRANSITIONS,
                           lambda action: authorise_task_action(access, order, task, action))
    commands.transition_task(commands.WorkCommand(db, access), order, task, data)
    detail = resources.load_task_detail(db, task)
    db.commit()
    # Task transition delivery can be scheduled after this commit.
    return detail
