from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import datetime, timedelta
from hashlib import sha256
import json
import re
import secrets

import pytest

from compliance.http import PROBLEMS, require

case = pytest.mark.wb_case
SETTINGS = {"name": "Compliance Field Services", "currency": "GBP", "timeZone": "Europe/London"}
TOKEN_COLUMNS = {"id", "user_id", "digest", "issued_at", "expires_at", "created_at", "updated_at"}


def email():
    return f"compliance-{secrets.token_hex(12)}@example.test"


def registration(**fields):
    return {"name": "  Compliance User  ", "email": email(), "password": secrets.token_urlsafe(18)} | fields


def sign_in(api, login):
    body, _ = api.operation("createSession", 200, payload={
        "email": f" {login['email'].upper()} ", "password": login["password"],
    })
    return body


def path(organisation):
    return {"organisationId": organisation["organisationId"]}


def problem(body, code):
    require(body["type"] == PROBLEMS + code, f"Expected the {code} problem")


@case("startup.readiness")
def test_live_and_ready(api):
    api.probe("live")
    api.probe("ready")


@case("registration.founder", ("register", "positive"), ("register", "validation"))
def test_founder_registration(api, observer, evidence):
    details = registration(organisation=SETTINGS)
    registered, reply = api.operation("register", 201, payload=details)
    user = registered["user"]
    require(reply.header("Location") is None, "Registration has no Location")
    require(user["name"] == "Compliance User" and user["email"] == details["email"], "Normalise user name and email")
    repeated, _ = api.operation("register", 409, payload=details)
    problem(repeated, "duplicate_email")

    token = sign_in(api, details)["accessToken"]
    page, _ = api.operation("listMyMemberships", 200, token=token)
    require(page["total"] == len(page["items"]) == 1, "A founder has one initial membership")
    member = page["items"][0]
    organisation_id = member["organisation"]["id"]
    require(member["state"] == "active" and member["role"]["name"] == "Administrator" and member["version"] == 1,
            "The founder is an active Administrator at version one")
    permissions = observer.rows("SELECT name FROM permissions ORDER BY id")
    require(member["permissions"] == [row["name"] for row in permissions], "Administrator grants use catalogue order")
    organisation, _ = api.operation("getOrganisation", 200, token=token, path={"organisationId": organisation_id})
    require(organisation["version"] == 1 and all(organisation[key] == value for key, value in SETTINGS.items()),
            "Registration commits the initial organisation settings")
    rows = observer.rows("""
        SELECT password_hash FROM users WHERE id = :'user_id'::bigint
    """, user_id=user["id"])
    require(len(rows) == 1 and bool(re.fullmatch(r"\$2[by]\$12\$[./A-Za-z0-9]{53}", rows[0]["password_hash"])),
            "New user password uses bcrypt cost 12")
    roles = observer.rows("""
        SELECT name, is_administrator, ever_held, version FROM roles
        WHERE organisation_id = :'org'::bigint ORDER BY id
    """, org=organisation_id)
    require([row["name"] for row in roles] == ["Administrator", "Manager", "Technician", "Viewer"],
            "Create the four starting roles")
    require(all(row["version"] == 1 for row in roles) and roles[0]["is_administrator"] and roles[0]["ever_held"],
            "The initial Administrator role is protected and held")
    counter = observer.rows("""
        SELECT last_number FROM work_order_counters WHERE organisation_id = :'org'::bigint
    """, org=organisation_id)
    require(counter == [{"last_number": 0}], "Registration initialises the work order counter")
    activity = observer.rows("""
        SELECT record_type, action, before_values, actor_membership_id::text, occurred_at::text
        FROM activity_records WHERE organisation_id = :'org'::bigint
    """, org=organisation_id)
    require(sorted(row["record_type"] for row in activity) == ["membership", "organisation", "role", "role", "role", "role"],
            "Registration records all six created organisation-owned records")
    require(all(row["action"] == "created" and row["before_values"] is None
                and row["actor_membership_id"] == member["id"] for row in activity)
            and len({row["occurred_at"] for row in activity}) == 1, "Registration records one command time and actor")
    evidence["witnesses"].update(roles=len(roles), activityRecords=len(activity), bcryptCost=12, counter=0)


@case("registration.invitations", ("register", "positive"), ("register", "validation"), ("register", "isolation"))
def test_invitation_activation(api, observer, control, organisations, evidence):
    address, foreign_address = email(), email()
    parents = [organisation["organisationId"] for organisation in organisations[:2]]
    membership_ids = control.invitations(address, parents)
    foreign_id, = control.invitations(foreign_address, parents[:1])
    details = registration(email=f" {address.upper()} ")
    invalid, _ = api.operation("register", 422, payload=details | {"organisation": SETTINGS})
    problem(invalid, "validation_failed")
    require(invalid["errors"][0]["pointer"] == "/organisation", "Organisation settings are forbidden with invitations")
    rejected = observer.rows("SELECT id FROM users WHERE email = :'email'", email=address)
    require(rejected == [], "A rejected invitation registration leaves no user")

    result, _ = api.operation("register", 201, payload=details)
    token = sign_in(api, details | {"email": address})["accessToken"]
    page, _ = api.operation("listMyMemberships", 200, token=token)
    require(page["total"] == 2 and {item["id"] for item in page["items"]} == set(membership_ids),
            "Activate all invitations and preserve their IDs")
    require(all(item["role"]["name"] == "Viewer" and item["version"] == 2
                and item["state"] == "active" and item["userId"] == result["user"]["id"] for item in page["items"]),
            "Activated memberships retain roles and advance by one version")
    rows = observer.rows("""
        SELECT state, user_id FROM memberships WHERE id = :'mid'::bigint
    """, mid=foreign_id)
    require(rows == [{"state": "invited", "user_id": None}], "Other invited emails are untouched")
    activity = observer.rows("""
        SELECT record_id::text, actor_membership_id::text, action, occurred_at::text
        FROM activity_records
        WHERE record_type = 'membership' AND record_id IN (:'first'::bigint, :'second'::bigint)
    """, first=membership_ids[0], second=membership_ids[1])
    require({row["record_id"] for row in activity} == set(membership_ids)
            and all(row["action"] == "activated" and row["record_id"] == row["actor_membership_id"] for row in activity)
            and len({row["occurred_at"] for row in activity}) == 1, "Both activations share a command time")
    evidence["witnesses"].update(activatedMemberships=len(activity), unrelatedInvitationsUnchanged=1)


@case("registration.wire", ("register", "validation"))
@pytest.mark.parametrize(("details", "raw", "media", "status", "code"), [
    ({}, None, None, 422, "validation_failed"),
    ({"organisation": None}, None, None, 422, "validation_failed"),
    ({"organisation": {}}, None, None, 422, "validation_failed"),
    ({"organisation": SETTINGS | {"x~/": "surplus"}}, None, None, 422, "validation_failed"),
    ({"name": "x" * 121, "password": "é" * 37, "email": "bad"}, None, None, 422, "validation_failed"),
    (None, b'\xef\xbb\xbf{}', None, 400, "malformed_request"),
    (None, b'{"name":"\xff"}', None, 400, "malformed_request"),
    (None, b'{"name":"\\ud800"}', None, 400, "malformed_request"),
    (None, b'', None, 400, "malformed_request"),
    (None, b'[]', None, 422, "validation_failed"),
    (None, b'{}', "text/plain", 415, "unsupported_media_type"),
], ids=[
    "missing-settings", "null-settings", "incomplete-settings", "unknown-nested-field",
    "field-bounds", "bom", "invalid-utf8", "invalid-scalar",
    "missing-json", "wrong-top-level", "wrong-media",
])
def test_registration_wire(api, details, raw, media, status, code):
    body, _ = api.operation("register", status, payload=registration(**details) if details is not None else None,
                            raw=raw, media=media)
    problem(body, code)


@case("registration.duplicate-member", ("register", "validation"))
def test_registration_duplicate_member(api, observer):
    details = registration()
    raw = (json.dumps(details).encode()[:-1]
           + br', "organisation":{"name":"First","n\u0061me":"Last","currency":"GBP","timeZone":"Europe/London"}}')
    body, reply = api.operation("register", (400, 201), raw=raw)
    if reply.status == 400:
        problem(body, "malformed_request")
    else:
        organisations = observer.rows("""
            SELECT o.name FROM organisations o JOIN memberships m ON m.organisation_id = o.id
            WHERE m.user_id = :'user'::bigint
        """, user=body["user"]["id"])
        require(organisations == [{"name": "Last"}], "A duplicate escaped JSON name uses the last value")


@case("session.opaque-digest", ("createSession", "positive"))
def test_session_persists_only_digest(api, observer, administrator, evidence):
    user_id = administrator["userId"]
    before = observer.token_rows(user_id)
    result = sign_in(api, administrator)
    token = result["accessToken"]
    decoded = urlsafe_b64decode(token + "=")
    require(len(decoded) == 32 and urlsafe_b64encode(decoded).decode().rstrip("=") == token,
            "Token must encode 32 bytes in canonical unpadded base64url")
    require(result["tokenType"] == "Bearer", "Use the Bearer token type")
    added = [item["row"] for item in observer.token_rows(user_id) if item["id"] not in {row["id"] for row in before}]
    require(len(added) == 1 and set(added[0]) == TOKEN_COLUMNS, "One canonical token row is added")
    row = added[0]
    require(row["digest"] == sha256(token.encode("ascii")).hexdigest() and token not in str(row),
            "Persist only the token's lowercase SHA-256 digest")
    issued, expires = (datetime.fromisoformat(row[field]) for field in ("issued_at", "expires_at"))
    require(expires - issued == timedelta(hours=24), "Store a 24-hour validity window")
    announced = datetime.fromisoformat(result["expiresAt"])
    require(timedelta(0) <= expires - announced < timedelta(milliseconds=1), "Return the stored expiry truncated to ms")
    evidence["witnesses"].update(tokenBytes=len(decoded), digestMatches=True, expirySeconds=86400, tokenRowsAdded=1)


@case("session.invalid-credentials", ("createSession", "validation"))
def test_invalid_credentials_indistinguishable(api, administrator):
    wrong, _ = api.operation("createSession", 400, payload={
        "email": administrator["email"], "password": secrets.token_urlsafe(18),
    })
    unknown, _ = api.operation("createSession", 400, payload={
        "email": email(), "password": secrets.token_urlsafe(18),
    })
    problem(wrong, "invalid_credentials")
    require(wrong == unknown, "Unknown email and wrong password must return identical problems")
    bad, _ = api.operation("createSession", 422, payload={"email": "bad", "password": 12345678})
    problem(bad, "validation_failed")


@case("session.logout-current", ("deleteSession", "positive"), ("deleteSession", "isolation"),
      ("deleteSession", "validation"))
def test_logout_only_revokes_current(api, observer, administrator, evidence):
    current = sign_in(api, administrator)["accessToken"]
    sibling = sign_in(api, administrator)["accessToken"]
    require(current != sibling, "Each sign-in issues an independent token")
    body, _ = api.operation("deleteSession", 400, token=current, query="unexpected=1")
    problem(body, "invalid_parameters")
    api.operation("getMe", 200, token=current)
    api.operation("deleteSession", 204, token=current)
    revoked, _ = api.operation("getMe", 401, token=current)
    problem(revoked, "unauthenticated")
    api.operation("getMe", 200, token=sibling)
    rows = observer.token_rows(administrator["userId"])
    digests = {item["row"]["digest"] for item in rows}
    require(sha256(current.encode()).hexdigest() not in digests
            and sha256(sibling.encode()).hexdigest() in digests, "Only the current canonical row was deleted")
    evidence["witnesses"].update(currentRowDeleted=True, siblingRowPresent=True)


@case("auth.bearer", *((operation, "isolation") for operation in (
    "deleteSession", "getMe", "listMyMemberships", "getOrganisation", "updateOrganisation",
)))
@pytest.mark.parametrize("kind", ["missing", "malformed", "expired", "revoked"])
def test_protected_operations_reject_invalid_bearer(api, control, administrator, organisations, kind):
    headers = {}
    if kind == "malformed":
        headers["authorisation"] = "Bearer invalid"
    if kind == "expired":
        headers["token"] = control.token(administrator["userId"], expired=True)
    if kind == "revoked":
        headers["token"] = control.token(administrator["userId"])
        api.operation("deleteSession", 204, **headers)
    for operation, target in (
        ("deleteSession", None), ("getMe", None), ("listMyMemberships", None),
        ("getOrganisation", path(organisations[0])), ("updateOrganisation", path(organisations[0])),
    ):
        response, _ = api.operation(operation, 401, path=target, query="unknown=1", **headers)
        problem(response, "unauthenticated")


@case("auth.read-witness", ("getMe", "positive"), ("getMe", "validation"), ("getMe", "isolation"))
def test_minted_token_and_reads_do_not_write(api, control, observer, administrator, organisations, evidence):
    user_id = administrator["userId"]
    token = control.token(user_id)
    before = observer.token_rows(user_id)
    me, _ = api.operation("getMe", 200, token=token)
    require(me["id"] == user_id and me["email"] == administrator["email"], "Read only the authenticated user")
    api.operation("listMyMemberships", 200, token=token)
    api.operation("getOrganisation", 200, token=token, path=path(organisations[0]))
    invalid, _ = api.operation("getMe", 400, token=token, query="unexpected=1")
    problem(invalid, "invalid_parameters")
    after = observer.token_rows(user_id)
    require(before == after, "Authenticated reads must preserve token rows, xmin and ctid")
    evidence["witnesses"].update(tokenRowsUnchanged=len(after), tupleIdentityUnchanged=True, harnessTokenAccepted=True)


@case("memberships.self-page", ("listMyMemberships", "positive"), ("listMyMemberships", "validation"),
      ("listMyMemberships", "isolation"))
def test_self_memberships_pagination(api, control, observer, organisations):
    login = organisations[0]["roleLogins"]["Technician"]
    token = control.token(login["userId"])
    expected = observer.rows("""
        SELECT id::text, organisation_id::text, state
        FROM memberships WHERE user_id = :'user'::bigint ORDER BY created_at DESC, id::text COLLATE "C"
    """, user=login["userId"])
    page, _ = api.operation("listMyMemberships", 200, token=token, query="limit=1&offset=%30")
    require(page["total"] == len(expected) and page["limit"] == 1 and page["offset"] == 0,
            "Pagination reports the user's full total and requested bounds")
    row, = page["items"]
    require(row["id"] == expected[0]["id"] and row["organisation"]["id"] == expected[0]["organisation_id"],
            "Read only the user's first ordered membership")
    grants = observer.rows("""
        SELECT p.name
        FROM memberships m
        JOIN role_permissions rp ON rp.organisation_id = m.organisation_id AND rp.role_id = m.role_id
        JOIN permissions p ON p.id = rp.permission_id
        WHERE m.id = :'membership'::bigint ORDER BY p.id
    """, membership=expected[0]["id"])
    require(row["permissions"] == [grant["name"] for grant in grants], "Read the current role's grants in catalogue order")
    filtered, _ = api.operation("listMyMemberships", 200, token=token, query="state=active")
    require(filtered["total"] == sum(item["state"] == "active" for item in expected), "Filter before counting")
    no_invites, _ = api.operation("listMyMemberships", 200, token=token, query="state=invited")
    require(no_invites == {"items": [], "offset": 0, "limit": 25, "total": 0}, "No invitations are linked to the user")
    empty, _ = api.operation("listMyMemberships", 200, token=token, query="offset=2147483647")
    require(empty["items"] == [] and empty["total"] == len(expected), "Preserve totals past the last result")
    for query in ("limit=0", "offset=00", "state=unknown", "limit=1&%6cimit=2", "offset=2147483648"):
        invalid, _ = api.operation("listMyMemberships", 400, token=token, query=query)
        problem(invalid, "invalid_parameters")
    malformed, _ = api.operation("listMyMemberships", 400, token=token, query="state=%FF")
    problem(malformed, "malformed_request")


@case("organisation.access", ("getOrganisation", "positive"), ("getOrganisation", "validation"),
      ("getOrganisation", "isolation"), ("updateOrganisation", "isolation"))
def test_organisation_access_and_precedence(api, control, observer, administrator, organisations):
    home = organisations[0]
    token = control.token(administrator["userId"])
    own, _ = api.operation("getOrganisation", 200, token=token, path=path(home))
    require(own["id"] == home["organisationId"] and own["timeZone"] == home["timeZone"],
            "Read the settings of the organisation addressed by the path")
    for invalid_id in ("9223372036854775808", "01"):
        invalid, _ = api.operation("getOrganisation", 400, token=token, path={"organisationId": invalid_id})
        problem(invalid, "invalid_parameters")
    slashed, reply = api.operation("getOrganisation", (400, 404), token=token, path={"organisationId": "1/2"})
    problem(slashed, "not_found" if reply.status == 404 else "invalid_parameters")
    visible = observer.rows("""
        SELECT organisation_id::text AS id FROM memberships WHERE user_id = :'user'::bigint AND state = 'active'
    """, user=administrator["userId"])
    foreign = next(item for item in organisations if item["organisationId"] not in {row["id"] for row in visible})
    for operation in ("getOrganisation", "updateOrganisation"):
        hidden, _ = api.operation(operation, 404, token=token, path=path(foreign), query="unknown=1")
        absent, _ = api.operation(operation, 404, token=token, path={"organisationId": "9223372036854775807"})
        problem(hidden, "not_found")
        require(hidden == absent, "Hidden and absent organisations return the same problem")
    viewer = control.token(home["roleLogins"]["Viewer"]["userId"])
    api.operation("getOrganisation", 200, token=viewer, path=path(home))
    denied, _ = api.operation("updateOrganisation", 403, token=viewer, path=path(home), raw=b"broken", media="text/plain")
    problem(denied, "forbidden")

    suspended, = observer.rows("""
        SELECT user_id::text FROM memberships
        WHERE state = 'suspended' AND organisation_id = :'org'::bigint ORDER BY id LIMIT 1
    """, org=home["organisationId"])
    suspended_token = control.token(suspended["user_id"])
    memberships, _ = api.operation("listMyMemberships", 200, token=suspended_token, query="state=suspended")
    require(memberships["total"] >= 1, "A suspended membership remains visible to its user")
    blocked, _ = api.operation("getOrganisation", 404, token=suspended_token, path=path(home))
    require(blocked == hidden, "Suspended membership does not grant access to the organisation")


@case("organisation.patch", ("updateOrganisation", "positive"), ("updateOrganisation", "validation"))
def test_patch_version_noop_and_activity(api, observer, evidence):
    details = registration(organisation=SETTINGS)
    api.operation("register", 201, payload=details)
    token = sign_in(api, details)["accessToken"]
    page, _ = api.operation("listMyMemberships", 200, token=token)
    membership, = page["items"]
    identity = path({"organisationId": membership["organisation"]["id"]})
    original, _ = api.operation("getOrganisation", 200, token=token, path=identity)
    for patch in (
        {"name": "New"},
        {"version": "1", "name": "New"},
        {"version": 1},
        {"version": 1, "currency": "USD"},
        {"version": 1, "timeZone": "Factory"},
    ):
        invalid, _ = api.operation("updateOrganisation", 422, token=token, path=identity, payload=patch)
        problem(invalid, "validation_failed")

    changed, _ = api.operation("updateOrganisation", 200, token=token, path=identity,
                               payload={"version": original["version"], "name": "  Updated Organisation  ", "timeZone": "Etc/UTC"})
    require(changed == original | {"version": original["version"] + 1, "name": "Updated Organisation",
                                   "timeZone": "Etc/UTC", "updatedAt": changed["updatedAt"]},
            "A successful PATCH applies only mutable fields and increments the version")
    stale, _ = api.operation("updateOrganisation", 409, token=token, path=identity,
                             payload={"version": original["version"], "name": "Stale update"})
    problem(stale, "stale_version")
    before, = observer.rows("""
        SELECT xmin::text, ctid::text, updated_at::text FROM organisations WHERE id = :'org'::bigint
    """, org=changed["id"])
    no_op, _ = api.operation("updateOrganisation", 200, token=token, path=identity,
                             payload={"version": changed["version"], "name": " Updated Organisation "})
    require(no_op == changed, "An identical PATCH retains timestamps and version")
    after, = observer.rows("""
        SELECT xmin::text, ctid::text, updated_at::text FROM organisations WHERE id = :'org'::bigint
    """, org=changed["id"])
    require(before == after, "An identical PATCH leaves the organisation tuple unchanged")
    updates = observer.rows("""
        SELECT actor_membership_id::text, before_values, after_values
        FROM activity_records WHERE organisation_id = :'org'::bigint
          AND record_type = 'organisation' AND action = 'updated'
    """, org=changed["id"])
    require(updates == [{
        "actor_membership_id": membership["id"],
        "before_values": {"name": original["name"], "timeZone": original["timeZone"]},
        "after_values": {"name": changed["name"], "timeZone": changed["timeZone"]},
    }], "Only the changed fields of the successful PATCH appear in activity")
    evidence["witnesses"].update(versionDelta=1, staleStatus=409, noOpTupleUnchanged=True, appendedActivityRecords=1)
