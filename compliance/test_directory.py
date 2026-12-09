from dataclasses import replace

from compliance.directory_fixtures import add_member, create_role, found, member_path, role_path, roles
from compliance.http import require
from compliance.isolation import ABSENT_ID
from compliance.test_tracer import SETTINGS, case, email, path, problem, registration, sign_in

CATALOGUE = [
    "update_organisation", "manage_memberships", "manage_roles", "manage_customers", "manage_projects",
    "see_all_work", "manage_work_orders", "approve_work_orders", "sign_off_work_orders", "own_work_orders",
    "be_assigned_tasks", "contribute", "see_activity_log", "see_reports",
]
STARTING_GRANTS = {
    "Administrator": CATALOGUE,
    "Manager": CATALOGUE[3:],
    "Technician": ["be_assigned_tasks", "contribute"],
    "Viewer": ["see_all_work", "see_reports"],
}


@case("directory.seeded_roles", ("listRoles", "positive"), ("listRoles", "isolation"),
      ("listMemberships", "isolation"), ("listMyMemberships", "positive"))
def test_seeded_directory_roles(api, organisations):
    first, largest = organisations[0], organisations[-1]
    tokens = {}
    first_roles = None
    for name, grants in STARTING_GRANTS.items():
        login = first["roleLogins"][name]
        token = tokens[name] = sign_in(api, login)["accessToken"]
        memberships, _ = api.operation("listMyMemberships", 200, token=token)
        local = next((item for item in memberships["items"] if item["id"] == login["membershipId"]), None)
        require(local is not None and local["role"]["name"] == name and local["permissions"] == grants,
                "Seeded logins resolve their own membership and exact starting grants")
        page, _ = api.operation("listRoles", 200, path=path(first), token=token)
        if first_roles is None:
            first_roles = page
        require(first_roles == page and page["total"] == 4, "Every active starting role can list the organisation's roles")
        members, _ = api.operation("listMemberships", 200, path=path(first), token=token)
        require(all(("email" in item) == (name == "Administrator") for item in members["items"]),
                "Among starting roles only Administrator can see membership email")

    shared = largest["roleLogins"]["Viewer"]
    require(shared["userId"] == first["roleLogins"]["Technician"]["userId"],
            "Small supplies one user with different roles in the two organisations")
    memberships, _ = api.operation("listMyMemberships", 200, token=tokens["Technician"])
    largest_membership = next((item for item in memberships["items"] if item["id"] == shared["membershipId"]), None)
    require(largest_membership is not None and largest_membership["permissions"] == STARTING_GRANTS["Viewer"],
            "The shared user's other membership resolves its own grants")
    for organisation in (largest, first, largest):
        page, _ = api.operation("listRoles", 200, path=path(organisation), token=tokens["Technician"])
        if organisation == first:
            require(page == first_roles, "Returning to the first organisation restores its directory scope")
        else:
            require(page["total"] == 4 and {item["id"] for item in page["items"]}.isdisjoint(
                item["id"] for item in first_roles["items"]), "The shared user sees distinct role records in each organisation")
        denied, _ = api.operation("listRoles", 404, path=path(largest), token=tokens["Administrator"])
        problem(denied, "not_found")


@case("roles.catalogue_and_pages", ("listRoles", "positive"), ("listRoles", "validation"))
def test_roles_catalogue_and_pages(api, observer, control, evidence):
    founder = found(api, control)
    foreign = found(api, control)
    create_role(api, foreign, "Foreign role", [])
    custom = create_role(api, founder, "  Custom role  ", ["see_reports", "manage_roles", "contribute"])
    require(custom["name"] == "Custom role" and custom["permissions"] == ["manage_roles", "contribute", "see_reports"],
            "Normalise role names and return custom grants in catalogue order")
    require(observer.rows("SELECT name FROM permissions ORDER BY id") == [{"name": name} for name in CATALOGUE],
            "The canonical catalogue contains the fourteen fixed grants")

    listed = roles(api, founder)
    require({name: role["permissions"] for name, role in listed.items()} ==
            STARTING_GRANTS | {"Custom role": custom["permissions"]}, "List only the organisation's roles and grants")
    listing = {"path": founder.path, "token": founder.token}
    page, _ = api.operation("listRoles", 200, **listing, query="offset=1&limit=2")
    all_ids = [role["id"] for role in listed.values()]
    expected_starting = sorted(all_ids[1:])
    require(all_ids == [custom["id"], *expected_starting], "Use creation time and ASCII ID ordering")
    require(page == {"items": list(listed.values())[1:3], "offset": 1, "limit": 2, "total": 5},
            "Role paging keeps the scoped total")
    past, _ = api.operation("listRoles", 200, **listing, query="offset=2147483647")
    require(past == {"items": [], "offset": 2147483647, "limit": 25, "total": 5}, "Return an empty past-end role page")
    rejected, _ = api.operation("listRoles", 400, **listing, query="limit=101")
    problem(rejected, "invalid_parameters")
    evidence["witnesses"]["catalogueSize"] = len(CATALOGUE)


@case("roles.lifetime_and_wire",
      ("createRole", "positive"), ("createRole", "validation"), ("updateRole", "positive"),
      ("updateRole", "validation"), ("deleteRole", "positive"), ("deleteRole", "validation"))
def test_role_lifetime_and_wire(api, control, observer):
    founder = found(api, control)
    starter = roles(api, founder)
    unused = create_role(api, founder, "Empty grants", [])
    require(unused["permissions"] == [] and unused["version"] == 1, "An empty role starts at version one")
    request = {"path": founder.path, "token": founder.token}
    for payload, status, code in [
        ({"name": "  eMPTY gRANTS ", "permissions": []}, 409, "duplicate_name"),
        ({"name": "administrator", "permissions": []}, 409, "duplicate_name"),
        ({"name": "Wrong grants", "permissions": {}}, 422, "invalid_type"),
        ({"name": "Wrong grants", "permissions": ["contribute", "contribute"]}, 422, "duplicate"),
        ({"name": "Wrong grants", "permissions": ["no_such_grant"]}, 422, "invalid_value"),
        ({"name": "Wrong grants", "permissions": [None]}, 422, "invalid_type"),
        ({"name": "x" * 81, "permissions": []}, 422, "out_of_range"),
    ]:
        result, _ = api.operation("createRole", status, **request, payload=payload)
        if status == 422:
            problem(result, "validation_failed")
            require(result["errors"][0]["code"] == code, "Role validation reports the field error")
        else:
            problem(result, code)

    role_request = {"path": role_path(founder, unused), "token": founder.token}
    result, _ = api.operation("updateRole", 409, **role_request, payload={"version": 2, "name": "Viewer"})
    problem(result, "stale_version")
    result, _ = api.operation("updateRole", 409, **role_request, payload={"version": 1, "name": "Viewer"})
    problem(result, "duplicate_name")
    result, _ = api.operation("updateRole", 422, **role_request, payload={"version": 1})
    problem(result, "validation_failed")
    edited, _ = api.operation("updateRole", 200, **role_request, payload={
        "version": 1, "name": "Renamed", "permissions": ["see_reports", "see_all_work"],
    })
    no_op, _ = api.operation("updateRole", 200, **role_request, payload={
        "version": 2, "name": " Renamed ", "permissions": ["see_all_work", "see_reports"],
    })
    require(edited == no_op and edited["version"] == 2, "A reordered grant set leaves the role unchanged")

    administrator = {"path": role_path(founder, starter["Administrator"]), "token": founder.token}
    for method, params in (("updateRole", {"payload": {"version": 1, "name": "New administrator"}}),
                           ("deleteRole", {"query": "version=1"})):
        result, _ = api.operation(method, 409, **administrator, **params)
        problem(result, "lifecycle_conflict")

    held = create_role(api, founder, "Once held", [])
    invited = add_member(api, founder, email(), held)
    api.operation("updateMembership", 200, path=member_path(founder, invited), token=founder.token,
                  payload={"version": 1, "roleId": starter["Viewer"]["id"]})
    refused, _ = api.operation("deleteRole", 409, path=role_path(founder, held), token=founder.token, query="version=1")
    problem(refused, "lifecycle_conflict")
    result, _ = api.operation("deleteRole", 400, **role_request)
    problem(result, "invalid_parameters")
    require([(field["location"], field["pointer"], field["code"]) for field in result["errors"]] ==
            [("query", "version", "required")], "Deletion requires a query version")
    result, _ = api.operation("deleteRole", 409, **role_request, query="version=1")
    problem(result, "stale_version")
    api.operation("deleteRole", 204, **role_request, query="version=2")
    persisted = observer.rows("""
        SELECT action, before_values, after_values FROM activity_records
        WHERE organisation_id = :'org'::bigint AND record_type = 'role' AND record_id = :'role'::bigint
        ORDER BY id
    """, org=founder.path["organisationId"], role=unused["id"])
    require(persisted == [
        {"action": "created", "before_values": None, "after_values": {"name": "Empty grants", "permissions": []}},
        {"action": "updated", "before_values": {"name": "Empty grants", "permissions": []},
         "after_values": {"name": "Renamed", "permissions": ["see_all_work", "see_reports"]}},
        {"action": "deleted", "before_values": {"name": "Renamed", "permissions": ["see_all_work", "see_reports"]},
         "after_values": None},
    ], "Only committed public role changes produce activity")


@case("memberships.invite_and_register",
      ("createMembership", "positive"), ("createMembership", "validation"),
      ("updateMembership", "positive"), ("updateMembership", "validation"),
      ("register", "positive"), ("register", "validation"), ("register", "isolation"))
def test_membership_invitation(api, observer, control):
    founder, second = found(api, control), found(api, control)
    first_roles, second_roles = roles(api, founder), roles(api, second)
    address, unrelated = email(), email()
    invited = add_member(api, founder, f"  {address.upper()}  ", first_roles["Viewer"])
    other = add_member(api, second, address, second_roles["Technician"])
    untouched = add_member(api, second, unrelated, second_roles["Viewer"])
    require(invited["state"] == "invited" and invited["name"] is None and invited["userId"] is None
            and invited["email"] == address and invited["version"] == 1, "Return a normalised pending invitation")
    collection = {"path": founder.path, "token": founder.token}
    duplicate, _ = api.operation("createMembership", 409, **collection,
                                 payload={"email": address, "roleId": first_roles["Technician"]["id"]})
    problem(duplicate, "duplicate_membership")
    invalid, _ = api.operation("createMembership", 422, **collection, payload={"email": "broken", "roleId": 2})
    problem(invalid, "validation_failed")
    require({(field["pointer"], field["code"]) for field in invalid["errors"]} ==
            {("/email", "invalid_format"), ("/roleId", "invalid_type")}, "Validate membership body fields")

    mutation = {"path": member_path(founder, invited), "token": founder.token}
    stale, _ = api.operation("updateMembership", 409, **mutation, payload={"version": 2, "state": "active"})
    problem(stale, "stale_version")
    refused, _ = api.operation("updateMembership", 409, **mutation, payload={"version": 1, "state": "active"})
    problem(refused, "lifecycle_conflict")
    rerolled, _ = api.operation("updateMembership", 200, **mutation,
                                payload={"version": 1, "roleId": first_roles["Manager"]["id"]})
    require(rerolled["version"] == 2 and rerolled["state"] == "invited", "An invited membership can change role")

    details = registration(email=f" {address.upper()} ")
    rejected, _ = api.operation("register", 422, payload=details | {"organisation": SETTINGS})
    problem(rejected, "validation_failed")
    registered, _ = api.operation("register", 201, payload=details)
    user_id = registered["user"]["id"]
    token = control.token(user_id)
    page, _ = api.operation("listMyMemberships", 200, token=token)
    require({(item["id"], item["version"], item["role"]["name"], item["state"]) for item in page["items"]} ==
            {(invited["id"], 3, "Manager", "active"), (other["id"], 2, "Technician", "active")},
            "Registration activates all matching invitations and retains their current roles")
    unchanged, _ = api.operation("listMemberships", 200, path=second.path, token=second.token, query="state=invited")
    require(unchanged["items"] == [untouched] and unchanged["total"] == 1, "Other invitation emails remain pending")
    duplicate, _ = api.operation("createMembership", 409, **collection,
                                 payload={"email": address, "roleId": first_roles["Viewer"]["id"]})
    problem(duplicate, "duplicate_membership")
    activation = observer.rows("""
        SELECT action, actor_membership_id::text, occurred_at::text, before_values, after_values
        FROM activity_records WHERE record_type = 'membership' AND action = 'activated'
          AND record_id IN (:'first'::bigint, :'second'::bigint)
    """, first=invited["id"], second=other["id"])
    require({row["actor_membership_id"] for row in activation} == {invited["id"], other["id"]}
            and len({row["occurred_at"] for row in activation}) == 1
            and all(row["before_values"] == {"name": None, "state": "invited", "userId": None}
                    and row["after_values"] == {"name": "Compliance User", "state": "active", "userId": user_id}
                    for row in activation), "Each activation records just the changed public fields at one command time")


@case("memberships.scope_and_email", ("listMemberships", "positive"), ("listMemberships", "validation"),
      ("listMemberships", "isolation"))
def test_membership_pages(api, control):
    founder, viewer_user = found(api, control), found(api, control)
    viewer = roles(api, founder)["Viewer"]
    linked = add_member(api, founder, viewer_user.email, viewer)
    invitation = add_member(api, founder, email(), viewer)
    require(linked["state"] == "active" and linked["userId"] == viewer_user.user_id,
            "Adding an existing user creates an active membership immediately")

    page, _ = api.operation("listMemberships", 200, path=founder.path, token=founder.token, query="offset=1&limit=1")
    require(page == {"items": [linked], "offset": 1, "limit": 1, "total": 3},
            "Membership paging and totals are organisation-scoped")
    unprivileged, _ = api.operation("listMemberships", 200, path=founder.path, token=viewer_user.token,
                                     query="state=invited")
    require(unprivileged["total"] == 1 and unprivileged["items"] == [
        {key: value for key, value in invitation.items() if key != "email"},
    ], "Membership emails are withheld without manage_memberships")
    result, _ = api.operation("listMemberships", 400, path=founder.path, token=founder.token,
                              query="state=unknown&limit=0")
    problem(result, "invalid_parameters")
    require({(field["pointer"], field["code"]) for field in result["errors"]} ==
            {("state", "invalid_value"), ("limit", "out_of_range")}, "Reject unknown states and page bounds")


@case("directory.delegation_and_freshness",
      ("createMembership", "isolation"), ("updateMembership", "isolation"),
      ("createRole", "isolation"), ("updateRole", "isolation"), ("deleteRole", "isolation"))
def test_delegation_and_permission_freshness(api, control):
    founder, delegate, subject = found(api, control), found(api, control), found(api, control)
    base = roles(api, founder)
    limited = create_role(api, founder, "Directory manager", ["manage_roles", "manage_memberships"])
    elevated = create_role(api, founder, "Unused elevated", ["see_all_work"])
    member = add_member(api, founder, delegate.email, limited)
    high = add_member(api, founder, subject.email, base["Administrator"])
    permissions = {"path": founder.path, "token": delegate.token}
    simple = create_role(api, replace(founder, token=delegate.token),
                         "Delegable role", ["manage_memberships"])
    limited_member = add_member(api, founder, email(), simple)
    for operation, path, parameters in (
        ("createRole", founder.path, {"payload": {"name": "Forbidden", "permissions": ["see_all_work"]}}),
        ("updateRole", role_path(founder, simple), {"payload": {"version": 1, "permissions": ["see_all_work"]}}),
        ("updateRole", role_path(founder, elevated), {"payload": {"version": 1, "permissions": []}}),
        ("deleteRole", role_path(founder, elevated), {"query": "version=1"}),
        ("createMembership", founder.path, {"payload": {"email": email(), "roleId": elevated["id"]}}),
        ("updateMembership", member_path(founder, high), {"payload": {"version": 1, "roleId": simple["id"]}}),
        ("updateMembership", member_path(founder, limited_member),
         {"payload": {"version": 1, "roleId": elevated["id"]}}),
    ):
        denied, _ = api.operation(operation, 403, path=path, token=delegate.token, **parameters)
        problem(denied, "forbidden")

    role_request = {"path": role_path(founder, limited), "token": founder.token}
    api.operation("updateRole", 200, **role_request, payload={"version": 1, "permissions": ["manage_roles"]})
    visible, _ = api.operation("listMemberships", 200, **permissions)
    require(all("email" not in item for item in visible["items"]), "The next request loses the revoked email grant")
    denied, _ = api.operation("createMembership", 403, **permissions,
                              payload={"email": email(), "roleId": base["Viewer"]["id"]})
    problem(denied, "forbidden")
    api.operation("updateRole", 200, **role_request, payload={"version": 2, "permissions": ["manage_memberships"]})
    denied, _ = api.operation("createRole", 403, **permissions,
                              payload={"name": "Fresh role", "permissions": ["manage_memberships"]})
    problem(denied, "forbidden")
    visible, _ = api.operation("listMemberships", 200, **permissions)
    require(all("email" in item for item in visible["items"]), "The same token gets the newly granted permission")
    api.operation("updateMembership", 200, path=member_path(founder, member), token=founder.token,
                  payload={"version": 1, "roleId": base["Viewer"]["id"]})
    visible, _ = api.operation("listMemberships", 200, **permissions)
    require(all("email" not in item for item in visible["items"]), "Re-roling also changes permissions on the next request")

    for path, problems in (
        (role_path(founder, elevated), {400: "malformed_request", 403: "forbidden"}),
        (founder.path | {"roleId": ABSENT_ID}, {404: "not_found"}),
        (founder.path | {"roleId": "07"}, {400: "invalid_parameters"}),
    ):
        denied, reply = api.operation("updateRole", tuple(problems), path=path, token=delegate.token, raw=b"{")
        problem(denied, problems[reply.status])


@case("memberships.work_and_state_guard", ("updateMembership", "positive"), ("updateMembership", "validation"))
def test_suspension_guard(api, control, observer):
    founder, worker = found(api, control), found(api, control)
    role = roles(api, founder)["Manager"]
    linked = add_member(api, founder, worker.email, role)
    organisation_id = founder.path["organisationId"]
    ids = control.execute("""
        WITH customer AS (
            INSERT INTO customers(organisation_id, name) VALUES (:'org'::bigint, 'Suspension customer') RETURNING id
        ), project AS (
            INSERT INTO projects(organisation_id, customer_id, name, budget_minor)
            SELECT :'org'::bigint, id, 'Suspension project', 10000 FROM customer RETURNING id
        ), work AS (
            INSERT INTO work_orders(organisation_id, project_id, owner_membership_id, number, title)
            SELECT :'org'::bigint, id, :'worker'::bigint, 1, 'Suspension work order' FROM project RETURNING id
        )
        INSERT INTO tasks(organisation_id, work_order_id, assignee_membership_id, title, position,
                          estimated_minutes, hourly_rate_minor)
        SELECT :'org'::bigint, id, :'worker'::bigint, 'Suspension task', 1, 30, 100 FROM work
        RETURNING work_order_id::text || ' ' || id::text;
    """, org=organisation_id, worker=linked["id"])
    work_id, task_id = ids.split()
    arguments = {"path": member_path(founder, linked), "token": founder.token}
    suspend = {"version": 1, "state": "suspended"}

    refused, _ = api.operation("updateMembership", 409, **arguments, payload=suspend)
    problem(refused, "lifecycle_conflict")
    control.execute("""
        UPDATE work_orders SET owner_membership_id = :'owner'::bigint
        WHERE organisation_id = :'org'::bigint AND id = :'work'::bigint;
    """, owner=founder.membership_id, org=organisation_id, work=work_id)
    refused, _ = api.operation("updateMembership", 409, **arguments, payload=suspend)
    problem(refused, "lifecycle_conflict")
    control.execute("""
        UPDATE tasks SET state = 'done', actual_minutes = 30
        WHERE organisation_id = :'org'::bigint AND id = :'task'::bigint;
        UPDATE work_orders SET owner_membership_id = :'worker'::bigint, state = 'completed', approved_at = now()
        WHERE organisation_id = :'org'::bigint AND id = :'work'::bigint;
    """, worker=linked["id"], org=organisation_id, task=task_id, work=work_id)
    refused, _ = api.operation("updateMembership", 409, **arguments, payload=suspend)
    problem(refused, "lifecycle_conflict")
    control.execute("""
        UPDATE work_orders SET state = 'closed', closed_at = now()
        WHERE organisation_id = :'org'::bigint AND id = :'work'::bigint;
    """, org=organisation_id, work=work_id)
    suspended, _ = api.operation("updateMembership", 200, **arguments, payload=suspend)
    require(suspended["version"] == 2 and suspended["state"] == "suspended", "Terminal work permits suspension")
    duplicate, _ = api.operation("createMembership", 409, path=founder.path, token=founder.token,
                                 payload={"email": worker.email, "roleId": role["id"]})
    problem(duplicate, "duplicate_membership")
    response, _ = api.operation("listRoles", 404, path=founder.path, token=worker.token)
    problem(response, "not_found")
    resumed, _ = api.operation("updateMembership", 200, **arguments, payload={"version": 2, "state": "active"})
    api.operation("listRoles", 200, path=founder.path, token=worker.token)
    no_op, _ = api.operation("updateMembership", 200, **arguments, payload={"version": 3, "state": "active"})
    require(resumed == no_op and resumed["version"] == 3, "Resuming restores access and same-state patches are no-ops")
    actions = observer.rows("""
        SELECT action FROM activity_records
        WHERE organisation_id = :'org'::bigint AND record_type = 'membership' AND record_id = :'member'::bigint
        ORDER BY id
    """, org=organisation_id, member=linked["id"])
    require(actions == [{"action": action} for action in ["created", "suspended", "resumed"]],
            "Refusals and no-ops write no membership activity")
