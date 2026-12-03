from dataclasses import dataclass

from compliance.http import require
from compliance.test_tracer import SETTINGS, registration


@dataclass(frozen=True)
class Founder:
    path: dict
    user_id: str
    membership_id: str
    email: str
    token: str


def found(api, control):
    details = registration(organisation=SETTINGS)
    result, _ = api.operation("register", 201, payload=details)
    user = result["user"]
    token = control.token(user["id"])
    page, _ = api.operation("listMyMemberships", 200, token=token)
    require(page["total"] == 1, "A founder has one membership")
    member, = page["items"]
    return Founder({"organisationId": member["organisation"]["id"]}, user["id"], member["id"], user["email"], token)


def roles(api, founder):
    page, _ = api.operation("listRoles", 200, path=founder.path, token=founder.token)
    return {role["name"]: role for role in page["items"]}


def create_role(api, founder, name, permissions):
    role, reply = api.operation("createRole", 201, path=founder.path, token=founder.token,
                                payload={"name": name, "permissions": permissions})
    require(reply.header("Location") == f"/organisations/{founder.path['organisationId']}/roles/{role['id']}",
            "Role creation identifies the canonical item URI")
    return role


def add_member(api, founder, address, role):
    membership, reply = api.operation("createMembership", 201, path=founder.path, token=founder.token,
                                      payload={"email": address, "roleId": role["id"]})
    require(reply.header("Location") ==
            f"/organisations/{founder.path['organisationId']}/memberships/{membership['id']}",
            "Membership creation identifies the canonical item URI")
    return membership


def member_path(founder, membership):
    return founder.path | {"membershipId": membership["id"]}


def role_path(founder, role):
    return founder.path | {"roleId": role["id"]}
