from fastapi import APIRouter, Request, Response
from sqlalchemy.orm import joinedload

from ..db import Database
from ..models import Membership, Role, User
from ..wire import Body, INTEGER_MAX, PAGE_PARAMETERS, Parameter, instant, path_id, query, query_choice, query_integer
from . import commands, repository as repo, resources
from .auth import Authenticated, OrganisationAccess, revoke, sign_in
from .schemas import Credentials, MembershipCreate, MembershipPatch, OrganisationPatch, Registration, RoleCreate, RolePatch


router = APIRouter()
ORGANISATION = "/organisations/{organisationId}"
MEMBERSHIP_PAGE = PAGE_PARAMETERS | {"state": Parameter(query_choice("invited", "active", "suspended"))}


@router.post("/register", status_code=201, operation_id="register")
def register(request: Request, body: Body, db: Database):
    query(request)
    user = commands.register_user(db, body.validate(Registration))
    return {"user": resources.user_resource(user)}


@router.post("/session", operation_id="createSession")
def create_session(request: Request, body: Body, db: Database):
    query(request)
    raw, token = sign_in(db, body.validate(Credentials))
    return {"accessToken": raw, "tokenType": "Bearer", "expiresAt": instant(token.expires_at)}


@router.delete("/session", status_code=204, operation_id="deleteSession")
def delete_session(request: Request, db: Database, token: Authenticated):
    query(request)
    revoke(db, token)
    return Response(status_code=204)


@router.get("/me", operation_id="getMe")
def get_me(request: Request, db: Database, token: Authenticated):
    query(request)
    return resources.user_resource(db.get(User, token.user_id))


@router.get("/me/memberships", operation_id="listMyMemberships")
def list_my_memberships(request: Request, db: Database, token: Authenticated):
    parameters = query(request, **MEMBERSHIP_PAGE)
    state = parameters.pop("state")
    filters = [Membership.user_id == token.user_id]
    if state is not None:
        filters.append(Membership.state == state)
    members, total = repo.page(db, Membership, filters, **parameters, load=(
        joinedload(Membership.role), joinedload(Membership.user), joinedload(Membership.organisation),
    ))
    grants = repo.grants_by_role(db, [(member.organisation_id, member.role_id) for member in members])
    items = [
        resources.membership_resource(member, member.user, member.role) | {
            "organisation": resources.reference(member.organisation),
            "permissions": grants[member.organisation_id, member.role_id],
        }
        for member in members
    ]
    return resources.page_resource(items, total, **parameters)


@router.get(ORGANISATION, operation_id="getOrganisation")
def get_organisation(request: Request, db: Database, access: OrganisationAccess):
    query(request)
    return resources.organisation_resource(repo.organisation(db, access.organisation_id))


@router.patch(ORGANISATION, operation_id="updateOrganisation")
def update_organisation(request: Request, db: Database, body: Body, access: OrganisationAccess):
    organisation, access = commands.lock_access(db, access)
    access.require("update_organisation")
    query(request)
    commands.patch_organisation(db, access, organisation, body.validate(OrganisationPatch))
    return resources.organisation_resource(organisation)


@router.get(ORGANISATION + "/memberships", operation_id="listMemberships")
def list_memberships(request: Request, db: Database, access: OrganisationAccess):
    parameters = query(request, **MEMBERSHIP_PAGE)
    state = parameters.pop("state")
    filters = [Membership.organisation_id == access.organisation_id]
    if state is not None:
        filters.append(Membership.state == state)
    members, total = repo.page(db, Membership, filters, **parameters, load=(
        joinedload(Membership.role), joinedload(Membership.user),
    ))
    show_email = "manage_memberships" in access.permissions
    items = [resources.membership_resource(member, member.user, member.role, show_email=show_email) for member in members]
    return resources.page_resource(items, total, **parameters)


@router.post(ORGANISATION + "/memberships", status_code=201, operation_id="createMembership")
def create_membership(request: Request, response: Response, db: Database, body: Body, access: OrganisationAccess):
    access.require("manage_memberships")
    query(request)
    member, user, role = commands.add_membership(db, access, body.validate(MembershipCreate))
    response.headers["Location"] = f"/organisations/{member.organisation_id}/memberships/{member.id}"
    return resources.membership_resource(member, user, role, show_email=True)


@router.patch(ORGANISATION + "/memberships/{membershipId}", operation_id="updateMembership")
def update_membership(membershipId: str, request: Request, db: Database, body: Body, access: OrganisationAccess):
    membership_id = path_id(membershipId, "membershipId")
    _, access = commands.lock_access(db, access)
    member = repo.membership(db, access.organisation_id, membership_id)
    current_role = repo.role(db, access.organisation_id, member.role_id)
    access.require("manage_memberships")
    access.require_grants(repo.grants(db, access.organisation_id, current_role.id))
    query(request)
    role, updated_access = commands.patch_membership(db, access, member, current_role, body.validate(MembershipPatch))
    if updated_access is None:
        return Response(status_code=204)
    return resources.membership_resource(member, member.user, role,
                                         show_email="manage_memberships" in updated_access.permissions)


@router.get(ORGANISATION + "/roles", operation_id="listRoles")
def list_roles(request: Request, db: Database, access: OrganisationAccess):
    parameters = query(request, **PAGE_PARAMETERS)
    roles, total = repo.page(db, Role, [Role.organisation_id == access.organisation_id], **parameters)
    grants = repo.grants_by_role(db, [(role.organisation_id, role.id) for role in roles])
    items = [resources.role_resource(role, grants[role.organisation_id, role.id]) for role in roles]
    return resources.page_resource(items, total, **parameters)


@router.post(ORGANISATION + "/roles", status_code=201, operation_id="createRole")
def create_role(request: Request, response: Response, db: Database, body: Body, access: OrganisationAccess):
    _, access = commands.lock_access(db, access)
    access.require("manage_roles")
    query(request)
    data = body.validate(RoleCreate)
    role = commands.create_role(db, access, data)
    response.headers["Location"] = f"/organisations/{role.organisation_id}/roles/{role.id}"
    return resources.role_resource(role, data.permissions)


def lock_role(db: Database, access: OrganisationAccess, role_id: str):
    role_id = path_id(role_id, "roleId")
    _, access = commands.lock_access(db, access)
    role = repo.role(db, access.organisation_id, role_id)
    access.require("manage_roles")
    grants = repo.grants(db, access.organisation_id, role.id)
    access.require_grants(grants)
    return access, role, grants


@router.patch(ORGANISATION + "/roles/{roleId}", operation_id="updateRole")
def update_role(roleId: str, request: Request, db: Database, body: Body, access: OrganisationAccess):
    access, role, grants = lock_role(db, access, roleId)
    query(request)
    proposed = commands.patch_role(db, access, role, grants, body.validate(RolePatch))
    return resources.role_resource(role, proposed)


@router.delete(ORGANISATION + "/roles/{roleId}", status_code=204, operation_id="deleteRole")
def delete_role(roleId: str, request: Request, db: Database, access: OrganisationAccess):
    access, role, grants = lock_role(db, access, roleId)
    parameters = query(request, version=Parameter(query_integer(1, INTEGER_MAX), required=True))
    commands.delete_role(db, access, role, grants, parameters["version"])
    return Response(status_code=204)
