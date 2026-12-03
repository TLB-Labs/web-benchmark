from dataclasses import replace
from pathlib import Path

import pytest

from compliance.directory_fixtures import add_member, found, member_path, role_path, roles
from compliance.http import Api, Contract
from compliance.isolation import Invocation, check_isolation, isolation_cases
from compliance.postgres import FixtureControl
from compliance.test_tracer import email

OPERATIONS = (
    "listMemberships", "createMembership", "updateMembership",
    "listRoles", "createRole", "updateRole", "deleteRole",
)


def pytest_generate_tests(metafunc):
    if "isolation_case" in metafunc.fixturenames:
        contract = Contract(Path(__file__).resolve().parents[1])
        metafunc.parametrize("isolation_case", list(isolation_cases(contract, OPERATIONS)))


@pytest.fixture(scope="module")
def directory_isolation(attempt, contract):
    # The generated requests share these disposable inputs. Each denial leaves them untouched.
    api = Api(contract, {"http": []})
    control = FixtureControl(attempt.database)
    founder, outsider, suspended_user, invited_user = (found(api, control) for _ in range(4))
    primary_roles, foreign_roles = roles(api, founder), roles(api, outsider)
    viewer = primary_roles["Viewer"]
    add_member(api, founder, outsider.email, viewer)
    suspended = add_member(api, founder, suspended_user.email, viewer)
    api.operation("updateMembership", 200, token=founder.token, path=member_path(founder, suspended),
                  payload={"version": suspended["version"], "state": "suspended"})
    # A valid bearer with this email but no linked membership is a fixture-only
    # pairing. Registration and invitation creation cannot produce it.
    control.invitations(invited_user.email, [founder.path["organisationId"]])
    revoked = control.token(founder.user_id)
    api.operation("deleteSession", 204, token=revoked)
    actors = {
        "expired_bearer": control.token(founder.user_id, expired=True), "revoked_bearer": revoked,
        "missing_permission": outsider.token, "invited": invited_user.token, "suspended": suspended_user.token,
    }
    foreign_ids = outsider.path | {"membershipId": outsider.membership_id, "roleId": foreign_roles["Viewer"]["id"]}

    # The foreign organisation in the matrix must have no membership for the primary actor.
    normal = Invocation(founder.token, founder.path)
    invocations = {
        "listMemberships": normal,
        "createMembership": replace(normal, payload={"email": email(), "roleId": viewer["id"]}),
        "updateMembership": replace(normal, path=member_path(founder, suspended),
                                    payload={"version": suspended["version"] + 1, "roleId": viewer["id"]}),
        "listRoles": normal,
        "createRole": replace(normal, payload={"name": "Isolation role", "permissions": []}),
        "updateRole": replace(normal, path=role_path(founder, viewer),
                              payload={"version": viewer["version"], "permissions": []}),
        "deleteRole": replace(normal, path=role_path(founder, primary_roles["Technician"]), query="version=1"),
    }
    return invocations, actors, foreign_ids


def test_directory_isolation(api, directory_isolation, isolation_case):
    invocations, actors, foreign_ids = directory_isolation
    normal = invocations[isolation_case.operation]
    alternatives = {}
    if isolation_case.operation in {"createMembership", "updateMembership"}:
        alternatives["foreign_body_reference"] = replace(normal, payload=normal.payload | {"roleId": foreign_ids["roleId"]})
    check_isolation(api, isolation_case, normal, actors=actors, foreign_ids=foreign_ids, alternatives=alternatives)
