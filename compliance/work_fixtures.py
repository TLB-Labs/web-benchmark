from compliance.http import require
from compliance.test_tracer import problem
from compliance.test_work_records import create

TASK_FIELDS = {"title": "Check fittings", "position": 1, "estimatedMinutes": 30, "hourlyRateMinor": "121"}


def hierarchy(api, actor, *, budget="1000"):
    customer = create(api, "createCustomer", actor.token, actor.path, {"name": "Central library"})
    project = create(api, "createProject", actor.token, actor.path, {
        "customerId": customer["id"], "name": "Lighting maintenance", "budgetMinor": budget,
    })
    return customer, project


def order_payload(actor, project, **fields):
    return {"projectId": project["id"], "title": "Inspect lighting", "ownerId": actor.membership_id} | fields


def create_order(api, actor, project, **fields):
    order, reply = api.operation("createWorkOrder", 201, token=actor.token, path=actor.path,
                                 payload=order_payload(actor, project, **fields))
    require(order["version"] == 1 and order["state"] == "draft" and order["createdAt"] == order["updatedAt"],
            "Work order starts in draft at version one")
    require(reply.header("Location") == f"/organisations/{actor.path['organisationId']}/work-orders/{order['id']}",
            "Work order creation returns the canonical item URI")
    return order


def create_task(api, actor, order, **fields):
    task, reply = api.operation("createTask", 201, token=actor.token, path=order_path(actor, order),
                                payload=TASK_FIELDS | fields)
    require(task["version"] == 1 and task["state"] == "to_do" and task["createdAt"] == task["updatedAt"],
            "Task starts to-do at version one")
    require(reply.header("Location") == f"/organisations/{actor.path['organisationId']}/tasks/{task['id']}",
            "Task creation returns the canonical item URI")
    return task


def order_path(actor, order):
    return actor.path | {"workOrderId": order["id"]}


def task_path(actor, task):
    return actor.path | {"taskId": task["id"]}


def read_order(api, actor, order):
    return api.operation("getWorkOrder", 200, token=actor.token, path=order_path(actor, order))[0]


def read_task(api, actor, task):
    return api.operation("getTask", 200, token=actor.token, path=task_path(actor, task))[0]


def transition(api, actor, record, action, *, task=False, **fields):
    operation, target = ("transitionTask", task_path) if task else ("transitionWorkOrder", order_path)
    return api.operation(operation, 200, token=actor.token, path=target(actor, record),
                         payload={"version": record["version"], "action": action} | fields)[0]


def reject(api, operation, actor, path, code, *, status=409, **kwargs):
    body, _ = api.operation(operation, status, token=actor.token, path=path, **kwargs)
    problem(body, code)
    return body
