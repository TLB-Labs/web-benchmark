from urllib.parse import urlencode

import pytest

from compliance.http import require
from compliance.test_tracer import problem
from compliance.test_work_records import create, founder

case = pytest.mark.wb_case
ABSENT = "9223372036854775807"
OPERATIONS = {
    "listCustomers": None, "createCustomer": None, "getCustomer": "customerId", "updateCustomer": "customerId",
    "listProjects": None, "createProject": None, "getProject": "projectId", "updateProject": "projectId",
}


@pytest.fixture
def seeded_access(control, observer, organisations):
    home, foreign = organisations[:2]
    organisation_id = home["organisationId"]
    parent = {"organisationId": organisation_id}
    admin = home["roleLogins"]["Administrator"]
    suspended, = observer.rows("""
        SELECT user_id::text FROM memberships
        WHERE organisation_id = :'org'::bigint AND state = 'suspended' ORDER BY id LIMIT 1
    """, org=organisation_id)
    # An invitation for an authenticated email must never stand in for an
    # active user-linked membership. Keep this artificial input disposable.
    invited_user = foreign["roleLogins"]["Administrator"]
    invitation, = control.invitations(invited_user["email"], [organisation_id])
    try:
        yield parent, foreign["organisationId"], admin["userId"], suspended["user_id"], invited_user["userId"]
    finally:
        control.execute("DELETE FROM memberships WHERE id = :'invitation'::bigint", invitation=invitation)


@pytest.mark.parametrize("operation,parameter", [
    pytest.param(operation, parameter, id=operation, marks=case("work.isolation.boundary", (operation, "isolation")))
    for operation, parameter in OPERATIONS.items()
])
def test_operation_authentication_and_organisation(api, control, seeded_access, operation, parameter):
    parent, foreign, admin, suspended, invited = seeded_access
    target = parent | ({parameter: ABSENT} if parameter else {})
    expired = control.token(admin, expired=True)
    revoked = control.token(admin)
    api.operation("deleteSession", 204, token=revoked)
    for headers in [{}, {"authorisation": "Bearer invalid"}, {"token": expired}, {"token": revoked}]:
        denied, _ = api.operation(operation, 401, path=target, query="unknown=1", **headers)
        problem(denied, "unauthenticated")

    token = control.token(admin)
    failures = []
    for org, bearer in [(ABSENT, token), (foreign, token), (parent["organisationId"], control.token(suspended)),
                        (parent["organisationId"], control.token(invited))]:
        blocked, _ = api.operation(operation, 404, token=bearer, path=target | {"organisationId": org}, query="unknown=1")
        problem(blocked, "not_found")
        failures.append(blocked)
    require(all(failure == failures[0] for failure in failures), "Membership failures return the same generic problem")


@pytest.mark.parametrize("operation,parameter", [
    pytest.param(operation, parameter, id=operation, marks=case("work.isolation.target", (operation, "isolation")))
    for operation, parameter in OPERATIONS.items() if parameter
])
def test_target_visibility_and_precedence(api, control, observer, organisations, operation, parameter):
    home, foreign = organisations[:2]
    parent = {"organisationId": home["organisationId"]}
    table = {"customerId": "customers", "projectId": "projects"}[parameter]
    technician = home["visibility"]["login"]
    tech = control.token(technician["userId"])
    manager = control.token(home["roleLogins"]["Manager"]["userId"])
    viewer = control.token(home["roleLogins"]["Viewer"]["userId"])
    foreign_id, = observer.rows(f"""
        SELECT id::text FROM {table} WHERE organisation_id = :'org'::bigint ORDER BY id LIMIT 1
    """, org=foreign["organisationId"])
    visible_path = "w.project_id = x.id" if parameter == "projectId" else "p.customer_id = x.id"
    hidden, = observer.rows(f"""
        SELECT x.id::text FROM {table} x
        WHERE x.organisation_id = :'org'::bigint AND NOT EXISTS (
            SELECT 1 FROM work_orders w JOIN projects p ON p.id = w.project_id
            WHERE w.organisation_id = x.organisation_id AND {visible_path}
              AND (w.owner_membership_id = :'actor'::bigint OR EXISTS (
                SELECT 1 FROM tasks t WHERE t.work_order_id = w.id AND t.assignee_membership_id = :'actor'::bigint
              ))
        ) ORDER BY x.id LIMIT 1
    """, org=home["organisationId"], actor=technician["membershipId"])
    failures = []
    for token, identity in [(manager, ABSENT), (manager, foreign_id["id"]), (tech, hidden["id"])]:
        blocked, _ = api.operation(operation, 404, token=token, path=parent | {parameter: identity}, query="unknown=1")
        problem(blocked, "not_found")
        failures.append(blocked)
    require(failures[0] == failures[1] == failures[2], "Missing, foreign and invisible records are indistinguishable")

    if operation.startswith("update"):
        operation_get = operation.replace("update", "get")
        target = parent | {parameter: hidden["id"]}
        api.operation(operation_get, 200, token=viewer, path=target)
        forbidden, _ = api.operation(operation, 403, token=viewer, path=target, raw=b"broken", media="text/plain")
        problem(forbidden, "forbidden")
        denied, reply = api.operation(operation, (403, 422), token=viewer, path=target, payload={"version": "bad"})
        problem(denied, "forbidden" if reply.status == 403 else "validation_failed")
        invisible, _ = api.operation(operation, 404, token=tech, path=target, payload={"version": "bad"})
        require(invisible == failures[0], "An invalid body does not expose an invisible target")


@case("work.isolation.creates", ("createCustomer", "isolation"), ("createCustomer", "positive"),
      ("createProject", "isolation"), ("createProject", "positive"), ("updateProject", "validation"),
      ("listProjects", "isolation"))
def test_create_with_restricted_role_and_full_budget_guard(api, control, observer, founder, organisations, evidence):
    admin, parent = founder
    organisation = parent["organisationId"]
    user = organisations[0]["visibility"]["login"]["userId"]
    membership = control.execute("""
        WITH role AS (
            INSERT INTO roles (organisation_id, name, ever_held)
            VALUES (:'org'::bigint, 'Work coordinator', true) RETURNING id
        ), grants AS (
            INSERT INTO role_permissions (organisation_id, role_id, permission_id)
            SELECT :'org'::bigint, role.id, permissions.id FROM role, permissions
            WHERE permissions.name IN ('manage_customers', 'manage_projects', 'own_work_orders')
        )
        INSERT INTO memberships (organisation_id, role_id, user_id, state)
        SELECT :'org'::bigint, role.id, :'user'::bigint, 'active' FROM role RETURNING id::text
    """, org=organisation, user=user)
    limited = control.token(user)
    customer = create(api, "createCustomer", admin, parent, {"name": "Visible parent"})
    project_payload = {"customerId": customer["id"], "name": "Visible project", "budgetMinor": "100"}
    project = create(api, "createProject", admin, parent, project_payload)
    invisible_parent = create(api, "createCustomer", admin, parent, {"name": "Invisible parent"})
    foreign_customer, = observer.rows("""
        SELECT id::text FROM customers WHERE organisation_id = :'org'::bigint ORDER BY id LIMIT 1
    """, org=organisations[0]["organisationId"])

    for operation in ("createCustomer", "createProject"):
        viewer = organisations[0]["roleLogins"]["Viewer"]["userId"]
        blocked, _ = api.operation(operation, 403, token=control.token(viewer),
                                   path={"organisationId": organisations[0]["organisationId"]},
                                   raw=b"broken", media="text/plain")
        problem(blocked, "forbidden")

    admin_member, = observer.rows("""
        SELECT id::text FROM memberships WHERE organisation_id = :'org'::bigint AND id <> :'member'::bigint
    """, org=organisation, member=membership)
    control.execute("""
        WITH counter AS (
            UPDATE work_order_counters SET last_number = last_number + 2
            WHERE organisation_id = :'org'::bigint RETURNING last_number
        ), visible AS (
            INSERT INTO work_orders (organisation_id, project_id, owner_membership_id, number, title)
            SELECT :'org'::bigint, :'project'::bigint, :'owner'::bigint, last_number - 1, 'Visible draft' FROM counter
        ), hidden AS (
            INSERT INTO work_orders (organisation_id, project_id, owner_membership_id, number, title, state, approved_at)
            SELECT :'org'::bigint, :'project'::bigint, :'admin'::bigint, last_number, 'Hidden cancelled', 'cancelled', now()
            FROM counter RETURNING id
        )
        INSERT INTO tasks (organisation_id, work_order_id, assignee_membership_id, title, position, state,
                           estimated_minutes, actual_minutes, hourly_rate_minor)
        SELECT :'org'::bigint, id, :'admin'::bigint, 'Finished before cancellation', 1, 'done', 30, 120, 121 FROM hidden
    """, org=organisation, project=project["id"], owner=membership, admin=admin_member["id"])

    for token, identity in [(admin, ABSENT), (admin, foreign_customer["id"]), (limited, invisible_parent["id"])]:
        blocked, _ = api.operation("createProject", 404, token=token, path=parent,
                                   payload=project_payload | {"customerId": identity})
        problem(blocked, "not_found")
        missing, _ = api.operation("getCustomer", 404, token=token, path=parent | {"customerId": ABSENT})
        require(blocked == missing, "A foreign or invisible parent returns the same problem as an absent record")
    page, _ = api.operation("listProjects", 200, token=admin, path=parent,
                            query=urlencode({"customerId": foreign_customer["id"]}))
    require(page["total"] == 0 and page["items"] == [], "A foreign customer filter contributes no rows or totals")

    target = parent | {"projectId": project["id"]}
    visible, _ = api.operation("getProject", 200, token=limited, path=target)
    full, _ = api.operation("getProject", 200, token=admin, path=target)
    require(visible["committedMinor"] == "0" and visible["workScope"] == "visible"
            and visible["workOrderCountsByState"]["draft"] == 1, "Work order ownership grants visibility")
    require(full["committedMinor"] == "61" and full["actualValueMinor"] == "242"
            and full["remainingMinor"] == "39" and full["progressPercent"] == 100,
            "Done tasks in cancelled ever-approved work orders retain rounded value")
    blocked, _ = api.operation("updateProject", 409, token=limited, path=target,
                               payload={"version": visible["version"], "budgetMinor": "0"})
    problem(blocked, "budget_exceeded")
    edited, _ = api.operation("updateProject", 200, token=limited, path=target,
                              payload={"version": visible["version"], "budgetMinor": "61"})
    require(edited["budgetMinor"] == "61" and edited["remainingMinor"] == "61" and edited["version"] == 2,
            "A permitted budget edit checks the whole project and replies with visible roll-ups")

    for operation, payload, record_type in [
        ("createCustomer", {"name": "Created without work"}, "customer"),
        ("createProject", project_payload | {"name": "Created without work"}, "project"),
    ]:
        body, reply = api.operation(operation, 201, token=limited, path=parent, payload=payload)
        require(body is None and reply.header("Location") is None, "A newly invisible record returns a bodyless 201")
        created, = observer.rows("""
            SELECT record_id::text AS id, actor_membership_id::text AS actor
            FROM activity_records WHERE organisation_id = :'org'::bigint AND record_type = :'type'
              AND action = 'created' AND after_values ->> 'name' = :'name'
        """, org=organisation, type=record_type, name=payload["name"])
        require(created["actor"] == membership, "The bodyless create commits its activity with the caller")
        detail_operation = {"customer": "getCustomer", "project": "getProject"}[record_type]
        detail_path = parent | {f"{record_type}Id": created["id"]}
        missing, _ = api.operation(detail_operation, 404, token=limited, path=detail_path)
        problem(missing, "not_found")
        detail, _ = api.operation(detail_operation, 200, token=admin, path=detail_path)
        require(detail["name"] == payload["name"], "An all-work membership can read the committed record")
    evidence["witnesses"].update(bodylessCreatesCommitted=2, budgetCheckedBeyondVisibility=True)
