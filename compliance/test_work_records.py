import secrets
from urllib.parse import urlencode

import pytest

from compliance.http import require
from compliance.test_tracer import SETTINGS, problem, registration

case = pytest.mark.wb_case
ORDER_STATES = ("draft", "approved", "in_progress", "completed", "closed", "cancelled")


@pytest.fixture
def founder(api, control):
    user, _ = api.operation("register", 201, payload=registration(organisation=SETTINGS))
    token = control.token(user["user"]["id"])
    memberships, _ = api.operation("listMyMemberships", 200, token=token)
    membership, = memberships["items"]
    return token, {"organisationId": membership["organisation"]["id"]}


def create(api, operation, token, parent, payload):
    record, reply = api.operation(operation, 201, token=token, path=parent, payload=payload)
    collection = {"createCustomer": "customers", "createProject": "projects"}[operation]
    require(reply.header("Location") == f"/organisations/{parent['organisationId']}/{collection}/{record['id']}",
            "Visible create uses the canonical Location")
    require(record["version"] == 1 and record["state"] == "active"
            and record["createdAt"] == record["updatedAt"], "Create starts active at version one")
    return record


def patch(api, operation, token, target, record, **fields):
    updated, _ = api.operation(operation, 200, token=token, path=target,
                               payload={"version": record["version"], **fields})
    return updated


@case("work.customers.commands", ("createCustomer", "positive"), ("getCustomer", "positive"),
      ("updateCustomer", "positive"), ("updateCustomer", "validation"))
def test_customer_commands(api, founder, observer, evidence):
    token, parent = founder
    customer = create(api, "createCustomer", token, parent, {
        "name": f"  {'Æ' * 160}  ", "contactName": "  Lee Kelly  ",
        "email": "  LEE@EXAMPLE.TEST ", "phone": "+441234",
        "postalAddress": "Hall\r\nFloor\t2\rLondon", "notes": None,
    })
    target = parent | {"customerId": customer["id"]}
    public_fields = {
        "name": "Æ" * 160, "contactName": "Lee Kelly", "email": "lee@example.test",
        "phone": "+441234", "postalAddress": "Hall\nFloor\t2\nLondon", "notes": None, "state": "active",
    }
    require(all(customer[field] == value for field, value in public_fields.items()), "Normalise customer fields")
    require(api.operation("getCustomer", 200, token=token, path=target)[0] == customer, "Read full active detail")

    edited = patch(api, "updateCustomer", token, target, customer, email=None, notes="First\rSecond")
    require(edited["version"] == 2 and edited["email"] is None and edited["notes"] == "First\nSecond"
            and edited["contactName"] == customer["contactName"], "Edit and clear fields while retaining omitted values")
    repeat = patch(api, "updateCustomer", token, target, edited, notes="First\r\nSecond")
    require(repeat == edited, "An identical normalised patch leaves the record unchanged")

    archived = patch(api, "updateCustomer", token, target, edited, state="archived")
    require(archived["version"] == 3 and archived["state"] == "archived", "Archive advances version")
    require(api.operation("getCustomer", 200, token=token, path=target)[0] == archived, "Archived detail stays visible")
    require(patch(api, "updateCustomer", token, target, archived, state="archived") == archived,
            "Same-state archive is a no-op")
    for version, code in [(edited["version"], "stale_version"), (archived["version"], "lifecycle_conflict")]:
        rejected, _ = api.operation("updateCustomer", 409, token=token, path=target,
                                    payload={"version": version, "name": "New name"})
        problem(rejected, code)
    restored = patch(api, "updateCustomer", token, target, archived, state="active")
    require(restored["version"] == 4 and restored["state"] == "active", "Restore advances version")
    activity = observer.rows("""
        SELECT action, before_values AS before, after_values AS after,
               created_at = occurred_at AND updated_at = occurred_at AS one_time
        FROM activity_records WHERE organisation_id = :'org'::bigint AND record_type = 'customer'
          AND record_id = :'id'::bigint ORDER BY id
    """, org=parent["organisationId"], id=customer["id"])
    expected = [
        ("created", None, public_fields),
        ("updated", {"email": "lee@example.test", "notes": None}, {"email": None, "notes": "First\nSecond"}),
        ("archived", {"state": "active"}, {"state": "archived"}),
        ("restored", {"state": "archived"}, {"state": "active"}),
    ]
    require(activity == [dict(action=action, before=before, after=after, one_time=True)
                         for action, before, after in expected], "Only effective commands record customer activity")
    evidence["witnesses"].update(activityRecords=len(activity), rejectedAndNoOpPatchesPreservedVersion=True)


@case("work.projects.lifecycle", ("createProject", "positive"), ("createProject", "validation"),
      ("getProject", "positive"), ("updateProject", "positive"), ("updateProject", "validation"),
      ("updateCustomer", "validation"))
def test_project_lifecycle(api, founder, observer, evidence):
    token, parent = founder
    customer = create(api, "createCustomer", token, parent, {"name": "Customer"})
    customer_path = parent | {"customerId": customer["id"]}
    data = {"customerId": customer["id"], "name": "  Survey  ", "budgetMinor": "1000000000000",
            "description": "First\r\nSecond"}
    project = create(api, "createProject", token, parent, data)
    project_path = parent | {"projectId": project["id"]}
    require(project["customer"] == {"id": customer["id"], "name": "Customer"}
            and project["name"] == "Survey" and project["description"] == "First\nSecond",
            "Project keeps a shallow Customer reference and normalised fields")
    require(project["committedMinor"] == project["actualValueMinor"] == "0"
            and project["remainingMinor"] == data["budgetMinor"] and project["progressPercent"] == 0
            and project["workScope"] == "all" and project["workOrderCountsByState"] == dict.fromkeys(ORDER_STATES, 0),
            "An empty project has zero roll-ups across all work order states")

    blocked, _ = api.operation("updateCustomer", 409, token=token, path=customer_path,
                               payload={"version": 1, "state": "archived"})
    problem(blocked, "lifecycle_conflict")
    edited = patch(api, "updateProject", token, project_path, project, description=None, budgetMinor="0")
    require(edited["version"] == 2 and edited["description"] is None
            and edited["budgetMinor"] == edited["remainingMinor"] == "0", "Update and clear project fields")
    require(patch(api, "updateProject", token, project_path, edited, budgetMinor="0") == edited,
            "Identical budget patch preserves version")
    archived = patch(api, "updateProject", token, project_path, edited, state="archived")
    require(archived["state"] == "archived" and archived["version"] == 3, "Archive eligible project")
    page, _ = api.operation("listProjects", 200, token=token, path=parent)
    require(page["items"] == [] and page["total"] == 0, "Default project list excludes archived records")
    direct, _ = api.operation("getProject", 200, token=token, path=project_path)
    require(direct == archived, "Archived project detail stays visible")
    blocked, _ = api.operation("updateProject", 409, token=token, path=project_path,
                               payload={"version": 3, "name": "Renamed"})
    problem(blocked, "lifecycle_conflict")

    archived_customer = patch(api, "updateCustomer", token, customer_path, customer, state="archived")
    blocked, _ = api.operation("createProject", 409, token=token, path=parent, payload=data)
    problem(blocked, "lifecycle_conflict")
    for version, code in [(2, "stale_version"), (3, "lifecycle_conflict")]:
        blocked, _ = api.operation("updateProject", 409, token=token, path=project_path,
                                   payload={"version": version, "state": "active"})
        problem(blocked, code)
    patch(api, "updateCustomer", token, customer_path, archived_customer, state="active")
    restored = patch(api, "updateProject", token, project_path, archived, state="active")
    require(restored["version"] == 4 and restored["state"] == "active", "Restore under an active customer")

    activity = observer.rows("""
        SELECT action, before_values AS before, after_values AS after
        FROM activity_records WHERE organisation_id = :'org'::bigint AND record_type = 'project' ORDER BY id
    """, org=parent["organisationId"])
    expected = [
        ("created", None, data | {"name": "Survey", "description": "First\nSecond", "state": "active"}),
        ("updated", {"description": "First\nSecond", "budgetMinor": data["budgetMinor"]},
         {"description": None, "budgetMinor": "0"}),
        ("archived", {"state": "active"}, {"state": "archived"}),
        ("restored", {"state": "archived"}, {"state": "active"}),
    ]
    require(activity == [dict(action=action, before=before, after=after) for action, before, after in expected],
            "Only effective commands record project activity")
    evidence["witnesses"].update(activityRecords=len(activity), rejectedAndNoOpPatchesPreservedVersion=True)


@case("work.records.search-and-order", ("listCustomers", "positive"), ("listProjects", "positive"))
def test_list_search_order_and_paging(api, founder, control):
    token, parent = founder
    # Explicit IDs and microsecond timestamps distinguish lexical ties from
    # numeric ties and from ties introduced by response timestamp truncation.
    values = [("11", "2026-01-01 00:00:00.000001+00", "Mixed-%_!\\É", "active"),
              ("20", "2026-01-01 00:00:00.000002+00", "Mixed-%_!\\É", "active"),
              ("100", "2026-01-01 00:00:00.000002+00", "Mixed-%_!\\É", "archived"),
              ("13", "2026-01-01 00:00:00.000002+00", "Mixed-XZ!\\É", "active"),
              ("21", "2026-01-01 00:00:00.000002+00", "Mixed-%_!\\é", "active")]
    # A random namespace avoids collisions with seed IDs and entry-generated IDs.
    prefix = str(secrets.randbelow(9_000_000_000) + 1_000_000_000)
    for suffix, created, name, state in values:
        control.execute("""
            BEGIN;
            INSERT INTO customers (id, organisation_id, name, state, created_at, updated_at)
            VALUES (:'id', :'org', :'name', :'state', :'created', :'created');
            INSERT INTO projects (id, organisation_id, customer_id, name, budget_minor, state, created_at, updated_at)
            VALUES (:'id', :'org', :'id', :'name', 10, :'state', :'created', :'created');
            COMMIT;
        """, id=prefix + suffix, org=parent["organisationId"], name=name, state=state, created=created)

    def page(operation, total, expected, **query):
        body, _ = api.operation(operation, 200, path=parent, token=token, query=urlencode(query) or None)
        require([item["id"] for item in body["items"]] == [prefix + suffix for suffix in expected]
                and body["total"] == total and body["offset"] == query.get("offset", 0)
                and body["limit"] == query.get("limit", 25), "Match filtered rows, defaults, ordering and exact totals")
        return body

    literal = "  mIXED-%_!\\É  "
    page("listCustomers", 2, ["20", "11"], q=literal)
    page("listCustomers", 3, ["100", "20"], state="all", q=literal, limit=2)
    page("listCustomers", 3, ["11"], state="all", q=literal, offset=2)
    page("listCustomers", 3, [], state="all", q=literal, offset=2147483647, limit=100)
    page("listCustomers", 1, ["100"], state="archived", q=literal)
    page("listCustomers", 4, ["13", "20", "21", "11"])
    page("listProjects", 5, ["100", "13", "20", "21", "11"], state="all")
    body = page("listProjects", 1, ["100"], state="archived", customerId=prefix + "100")
    require(body["items"][0]["customer"] == {"id": prefix + "100", "name": values[2][2]},
            "Project summary carries only the addressed customer's shallow reference")
    page("listProjects", 0, [], customerId=prefix + "100")
    page("listProjects", 1, [], state="all", customerId=prefix + "20", offset=1)


@case("work.records.seeded-visibility", ("listCustomers", "isolation"), ("listProjects", "isolation"),
      ("getProject", "positive"), ("getProject", "isolation"), ("updateProject", "validation"))
def test_seeded_visibility_and_rollups(api, observer, control, organisations, evidence):
    home = organisations[0]
    parent = {"organisationId": home["organisationId"]}
    technician = home["visibility"]["login"]
    args = {"org": home["organisationId"]}
    projects = observer.rows("""
        SELECT p.id::text, p.customer_id::text, p.state, p.budget_minor, c.name AS customer_name
        FROM projects p JOIN customers c ON c.id = p.customer_id
        WHERE p.organisation_id = :'org'::bigint ORDER BY p.created_at DESC, p.id::text COLLATE "C"
    """, **args)
    customers = observer.rows("""
        SELECT id::text, state, name FROM customers WHERE organisation_id = :'org'::bigint
        ORDER BY created_at DESC, id::text COLLATE "C"
    """, **args)
    orders = observer.rows("""
        SELECT id::text, project_id::text, owner_membership_id::text, state, approved_at IS NOT NULL AS ever_approved
        FROM work_orders WHERE organisation_id = :'org'::bigint
    """, **args)
    tasks = observer.rows("""
        SELECT work_order_id::text, assignee_membership_id::text, state,
               estimated_minutes, actual_minutes, hourly_rate_minor
        FROM tasks WHERE organisation_id = :'org'::bigint
    """, **args)
    member_id = technician["membershipId"]
    assigned_orders = {task["work_order_id"] for task in tasks if task["assignee_membership_id"] == member_id}
    visible_orders = [order for order in orders if order["id"] in assigned_orders
                      or order["owner_membership_id"] == member_id]
    visible_project_ids = {order["project_id"] for order in visible_orders}
    visible_customer_ids = {project["customer_id"] for project in projects if project["id"] in visible_project_ids}
    tech_token = control.token(technician["userId"])
    manager_token = control.token(home["roleLogins"]["Manager"]["userId"])
    for operation, records, visible in [("listCustomers", customers, visible_customer_ids),
                                        ("listProjects", projects, visible_project_ids)]:
        active = [row["id"] for row in records if row["state"] == "active" and row["id"] in visible]
        require(len(active) > 1 and len(visible) < len(records), "Small has visible and hidden records")
        page, _ = api.operation(operation, 200, token=tech_token, path=parent, query="offset=1&limit=2")
        require(page["total"] == len(active) and [item["id"] for item in page["items"]] == active[1:3],
                "Apply work visibility before counting and paging active records")
        past_end, _ = api.operation(operation, 200, token=tech_token, path=parent, query="state=all&offset=2147483647")
        require(past_end["total"] == len(visible) and past_end["items"] == [], "Past-end total excludes hidden records")

    hidden_customer = next(row for row in customers if row["id"] not in visible_customer_ids)
    for operation, query in [
        ("listProjects", urlencode({"state": "all", "customerId": hidden_customer["id"]})),
        ("listProjects", "state=all&customerId=9223372036854775807"),
        ("listCustomers", urlencode({"state": "all", "q": hidden_customer["name"]})),
    ]:
        page, _ = api.operation(operation, 200, token=tech_token, path=parent, query=query)
        require(page["total"] == 0 and page["items"] == [], "Hidden and absent filters contribute no matches")

    def expected(project, scope, source):
        selected = {order["id"]: order for order in source if order["project_id"] == project["id"]}
        counts = dict.fromkeys(ORDER_STATES, 0)
        for order in selected.values():
            counts[order["state"]] += 1
        committed = actual = eligible = done = 0
        for task in tasks:
            order = selected.get(task["work_order_id"])
            if order is None:
                continue
            rate = task["hourly_rate_minor"]
            if task["state"] == "done":
                actual += (task["actual_minutes"] * rate + 30) // 60
            if order["ever_approved"] and task["state"] != "cancelled":
                committed += (task["estimated_minutes"] * rate + 30) // 60
                eligible += 1
                done += task["state"] == "done"
        return {
            "budgetMinor": str(project["budget_minor"]), "committedMinor": str(committed),
            "actualValueMinor": str(actual), "remainingMinor": str(project["budget_minor"] - committed),
            "progressPercent": 100 * done // eligible if eligible else 0,
            "workOrderCountsByState": counts, "workScope": scope,
        }

    hidden_project_ids = {order["project_id"] for order in orders if order not in visible_orders and order["ever_approved"]}
    mixed = next(project for project in projects if project["id"] in visible_project_ids & hidden_project_ids
                 and project["state"] == "active")
    target = parent | {"projectId": mixed["id"]}
    results = {}
    for scope, token, source in [("all", manager_token, orders), ("visible", tech_token, visible_orders)]:
        body, _ = api.operation("getProject", 200, token=token, path=target)
        require(all(body[field] == value for field, value in expected(mixed, scope, source).items()),
                "Calculate exact project roll-ups from the selected work orders and their tasks")
        require(body["customer"] == {"id": mixed["customer_id"], "name": mixed["customer_name"]},
                "Project detail includes a shallow customer reference")
        results[scope] = body
    require(results["all"]["workOrderCountsByState"] != results["visible"]["workOrderCountsByState"],
            "The project contains visible and hidden work orders")
    full = results["all"]
    require(int(full["committedMinor"]) > 0, "The seeded project has committed value")
    rejected, _ = api.operation("updateProject", 409, token=manager_token, path=target,
                                payload={"version": full["version"], "budgetMinor": "0"})
    problem(rejected, "budget_exceeded")
    open_project = next(project for project in projects if project["state"] == "active" and any(
        order["project_id"] == project["id"] and order["state"] not in {"closed", "cancelled"} for order in orders
    ))
    open_target = parent | {"projectId": open_project["id"]}
    detail, _ = api.operation("getProject", 200, token=manager_token, path=open_target)
    rejected, _ = api.operation("updateProject", 409, token=manager_token, path=open_target,
                                payload={"version": detail["version"], "state": "archived"})
    problem(rejected, "lifecycle_conflict")
    require(api.operation("getProject", 200, token=manager_token, path=target)[0] == full
            and api.operation("getProject", 200, token=manager_token, path=open_target)[0] == detail,
            "Rejected budget and archive changes preserve project detail and version")
    evidence["witnesses"].update(visibleListTotals=True, allAndVisibleRollups=True, rejectedProjectWritesUnchanged=True)


@case("work.records.query-validation", ("listCustomers", "validation"), ("listProjects", "validation"),
      ("getCustomer", "validation"), ("getProject", "validation"))
def test_query_and_path_validation(api, founder):
    token, parent = founder
    for operation, queries in [
        ("listCustomers", ["state=ACTIVE", "q=++", "q=" + "a" * 101, "q=a&%71=b", "q=%00",
                           "limit=0", "limit=101", "offset=2147483648", "offset=01"]),
        ("listProjects", ["q=search", "state=closed", "customerId=01", "customerId=9223372036854775808",
                          "limit=-1", "offset=00"]),
    ]:
        for query in queries:
            body, _ = api.operation(operation, 400, path=parent, token=token, query=query)
            problem(body, "invalid_parameters")
    for operation, parameter in [("getCustomer", "customerId"), ("getProject", "projectId")]:
        for value in ["01", "9223372036854775808"]:
            body, _ = api.operation(operation, 400, path=parent | {parameter: value}, token=token, query="junk=1")
            problem(body, "invalid_parameters")
            require(body["errors"][0]["location"] == "path", "Validate the addressed ID before unrelated query data")
        body, reply = api.operation(operation, (400, 404), path=parent | {parameter: "1/2"}, token=token, query="junk=1")
        problem(body, "not_found" if reply.status == 404 else "invalid_parameters")
        if reply.status == 400:
            require(body["errors"][0]["location"] == "path", "Validate an encoded-slash ID before unrelated query data")
    for query in ["q=%FF", "q=%X0"]:
        body, _ = api.operation("listCustomers", 400, path=parent, token=token, query=query)
        problem(body, "malformed_request")


@case("work.records.body-validation", ("createCustomer", "validation"), ("updateCustomer", "validation"),
      ("createProject", "validation"), ("updateProject", "validation"))
def test_body_validation(api, founder):
    token, parent = founder
    customer = create(api, "createCustomer", token, parent, {"name": "Customer"})
    project_payload = {"customerId": customer["id"], "name": "Survey", "budgetMinor": "10"}
    project = create(api, "createProject", token, parent, project_payload)
    customer_target = parent | {"customerId": customer["id"]}
    project_target = parent | {"projectId": project["id"]}
    for operation, target, payload, field, code in [
        ("createCustomer", parent, {}, "/name", "required"),
        ("createCustomer", parent, {"name": None}, "/name", "invalid_type"),
        ("createCustomer", parent, {"name": "Æ" * 161}, "/name", "out_of_range"),
        ("createCustomer", parent, {"name": "\u00a0"}, "/name", "invalid_format"),
        ("createCustomer", parent, {"name": "Customer", "contactName": "Æ" * 121}, "/contactName", "out_of_range"),
        ("createCustomer", parent, {"name": "Customer", "email": "a..b@example.test"}, "/email", "invalid_format"),
        ("createCustomer", parent, {"name": "Customer", "phone": "+01"}, "/phone", "invalid_format"),
        ("createCustomer", parent, {"name": "Customer", "postalAddress": "a" * 501}, "/postalAddress", "out_of_range"),
        ("createCustomer", parent, {"name": "Customer", "notes": "a\x00b"}, "/notes", "invalid_format"),
        ("createCustomer", parent, {"name": "Customer", "version": 1}, "/version", "unknown_field"),
        ("createProject", parent, project_payload | {"budgetMinor": 10}, "/budgetMinor", "invalid_type"),
        ("createProject", parent, project_payload | {"budgetMinor": "01"}, "/budgetMinor", "invalid_format"),
        ("createProject", parent, project_payload | {"budgetMinor": "1000000000001"}, "/budgetMinor", "out_of_range"),
        ("createProject", parent, project_payload | {"customerId": "00"}, "/customerId", "invalid_format"),
        ("updateCustomer", customer_target, {"version": 1}, "", "invalid_combination"),
        ("updateCustomer", customer_target, {"version": 1, "state": "archived", "notes": None}, "", "invalid_combination"),
        ("updateProject", project_target, {"version": 1, "customerId": customer["id"]}, "/customerId", "unknown_field"),
        ("updateProject", project_target, {"version": 1, "state": "archived", "budgetMinor": "10"}, "", "invalid_combination"),
    ]:
        invalid, _ = api.operation(operation, 422, path=target, token=token, payload=payload)
        problem(invalid, "validation_failed")
        require(any(err["location"] == "body" and err["pointer"] == field and err["code"] == code
                    for err in invalid["errors"]), "Return the expected body field and validation code")
    body, _ = api.operation("createCustomer", 415, path=parent, token=token, raw=b'{}', media="text/plain")
    problem(body, "unsupported_media_type")
    created, reply = api.operation("createCustomer", (400, 201), path=parent, token=token,
                                   raw=b'{"name":"First","name":"Second"}')
    if reply.status == 400:
        problem(created, "malformed_request")
    else:
        require(created is not None and created["name"] == "Second", "A duplicate customer name uses the last value")
        saved, _ = api.operation("getCustomer", 200, path=parent | {"customerId": created["id"]}, token=token)
        require(saved == created, "The accepted last value is persisted")
