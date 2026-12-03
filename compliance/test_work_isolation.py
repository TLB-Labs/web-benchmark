from dataclasses import replace
from pathlib import Path

import pytest

from compliance.directory_fixtures import add_member, create_role, found, member_path, roles
from compliance.http import Api, Contract, require
from compliance.isolation import Invocation, check_isolation, isolation_cases
from compliance.postgres import FixtureControl
from compliance.test_tracer import problem
from compliance.work_fixtures import (
    TASK_FIELDS, create_order, create_task, hierarchy, order_path, order_payload, read_order, task_path, transition,
)

OPERATIONS = (
    "listWorkOrders", "createWorkOrder", "getWorkOrder", "updateWorkOrder", "transitionWorkOrder",
    "listTasks", "createTask", "getTask", "updateTask", "deleteTask", "transitionTask",
)


def pytest_generate_tests(metafunc):
    if "work_isolation_case" in metafunc.fixturenames:
        contract = Contract(Path(__file__).resolve().parents[1])
        metafunc.parametrize("work_isolation_case", list(isolation_cases(contract, OPERATIONS)))


@pytest.fixture(scope="module")
def work_isolation(attempt, contract):
    api = Api(contract, {"http": []})
    control = FixtureControl(attempt.database)
    founder, foreign, restricted, suspended, invited = (found(api, control) for _ in range(5))
    primary_roles = roles(api, founder)
    add_member(api, founder, foreign.email, primary_roles["Viewer"])
    narrow_role = create_role(api, founder, "Restricted manager",
                              ["own_work_orders", "manage_work_orders", "sign_off_work_orders", "be_assigned_tasks"])
    restricted_member = add_member(api, founder, restricted.email, narrow_role)
    restricted = replace(restricted, membership_id=restricted_member["id"], path=founder.path)
    suspended_member = add_member(api, founder, suspended.email, primary_roles["Viewer"])
    api.operation("updateMembership", 200, token=founder.token, path=member_path(founder, suspended_member),
                  payload={"version": suspended_member["version"], "state": "suspended"})
    control.invitations(invited.email, [founder.path["organisationId"]])
    revoked = control.token(founder.user_id)
    api.operation("deleteSession", 204, token=revoked)

    _, foreign_project = hierarchy(api, foreign)
    foreign_order = create_order(api, foreign, foreign_project)
    foreign_task = create_task(api, foreign, foreign_order)
    foreign_ids = foreign.path | {"workOrderId": foreign_order["id"], "taskId": foreign_task["id"]}

    _, project = hierarchy(api, founder)
    hidden_order = create_order(api, founder, project)
    hidden_task = create_task(api, founder, hidden_order)
    _, hidden_project = hierarchy(api, founder)
    visible_order = create_order(api, founder, project, ownerId=restricted.membership_id)
    task = create_task(api, founder, visible_order, assigneeId=restricted.membership_id)
    completed_order = create_order(api, founder, project, ownerId=restricted.membership_id)
    done = create_task(api, founder, completed_order, assigneeId=restricted.membership_id)
    transition(api, founder, read_order(api, founder, completed_order), "approve")
    done = transition(api, founder, done, "start", task=True)
    done = transition(api, founder, done, "finish", task=True, actualMinutes=30)
    completed = transition(api, founder, read_order(api, founder, completed_order), "complete")

    actors = {
        "expired_bearer": control.token(founder.user_id, expired=True), "revoked_bearer": revoked,
        "missing_permission": foreign.token, "invited": invited.token, "suspended": suspended.token,
    }
    base = Invocation(founder.token, founder.path)
    order = replace(base, path=order_path(founder, visible_order))
    item = replace(base, path=task_path(founder, task))
    invocations = {
        "listWorkOrders": base,
        "createWorkOrder": replace(base, payload=order_payload(founder, project)),
        "getWorkOrder": order,
        "updateWorkOrder": replace(order, payload={"version": 2, "title": "Changed"}),
        "transitionWorkOrder": replace(base, path=order_path(founder, completed), payload={
            "version": completed["version"], "action": "refuse_sign_off", "reason": "Review", "taskIds": [done["id"]],
        }),
        "listTasks": order,
        "createTask": replace(order, payload=TASK_FIELDS),
        "getTask": item,
        "updateTask": replace(item, payload={"version": 1, "title": "Changed"}),
        "deleteTask": replace(item, query="version=1"),
        "transitionTask": replace(item, payload={"version": 1, "action": "cancel", "reason": "Duplicate"}),
    }
    foreign_fields = {
        "createWorkOrder": {"ownerId": foreign.membership_id},
        "updateWorkOrder": {"ownerId": foreign.membership_id},
        "transitionWorkOrder": {"taskIds": [foreign_task["id"]]},
        "createTask": {"assigneeId": foreign.membership_id},
        "updateTask": {"assigneeId": foreign.membership_id},
    }
    invisible_paths = {
        "getWorkOrder": order_path(founder, hidden_order),
        "updateWorkOrder": order_path(founder, hidden_order),
        "listTasks": order_path(founder, hidden_order),
        "createTask": order_path(founder, hidden_order),
        "getTask": task_path(founder, hidden_task),
        "updateTask": task_path(founder, hidden_task),
        "deleteTask": task_path(founder, hidden_task),
        "transitionTask": task_path(founder, hidden_task),
    }
    alternatives = {}
    for operation, normal in invocations.items():
        variants = alternatives[operation] = {}
        if operation in foreign_fields:
            variants["foreign_body_reference"] = replace(normal, payload=normal.payload | foreign_fields[operation])
        if operation in invisible_paths:
            variants["invisible_record"] = replace(normal, token=restricted.token, path=invisible_paths[operation])
    alternatives["createWorkOrder"]["invisible_record"] = replace(
        base, token=restricted.token, payload=order_payload(founder, hidden_project),
    )
    alternatives["transitionWorkOrder"]["invisible_record"] = replace(
        invocations["transitionWorkOrder"], token=restricted.token,
        payload=invocations["transitionWorkOrder"].payload | {"taskIds": [hidden_task["id"]]},
    )
    return invocations, actors, foreign_ids, alternatives, foreign_project


def test_work_isolation(api, work_isolation, work_isolation_case):
    invocations, actors, foreign_ids, alternatives, _ = work_isolation
    operation = work_isolation_case.operation
    check_isolation(api, work_isolation_case, invocations[operation], actors=actors,
                    foreign_ids=foreign_ids, alternatives=alternatives[operation])


@pytest.mark.wb_case("work.isolation.foreign-project", ("createWorkOrder", "isolation"), ("listWorkOrders", "isolation"))
def test_foreign_project_reference_and_filter(api, work_isolation):
    invocations, _, _, _, foreign_project = work_isolation
    creation = invocations["createWorkOrder"]
    denied, _ = api.operation("createWorkOrder", 404, token=creation.token, path=creation.path,
                              payload=creation.payload | {"projectId": foreign_project["id"]})
    problem(denied, "not_found")
    page, _ = api.operation("listWorkOrders", 200, token=creation.token, path=creation.path,
                            query=f"projectId={foreign_project['id']}")
    require(page["total"] == 0 and page["items"] == [], "Foreign project filters contribute no visible work")
