from rest_framework.permissions import BasePermission

from benchmark.problems import Problem
from benchmark.wire import path_id

from .queries import active_actor, lock_organisation, scoped_memberships, scoped_roles, visible


def require_grant(actor, grant):
    if grant not in actor.permission_names:
        raise Problem("forbidden")


def require_delegable(actor, grants):
    if not set(grants).issubset(actor.permission_names):
        raise Problem("forbidden")


class OrganisationAccess(BasePermission):
    def has_permission(self, request, view):
        organisation_id = path_id(view.kwargs["organisationId"], "organisationId")
        actor = active_actor(organisation_id, request.user.id)
        if request.method in view.organisation_lock_methods:
            view.organisation = lock_organisation(organisation_id, shared=view.organisation_lock_shared)
            actor = active_actor(organisation_id, request.user.id)
        view.actor = actor

        if "membershipId" in view.kwargs:
            target_id = path_id(view.kwargs["membershipId"], "membershipId")
            memberships = scoped_memberships(organisation_id).filter(id=target_id)
            if request.method == "PATCH":
                memberships = memberships.select_for_update(of=("self",))
            view.target = visible(memberships)
        elif "roleId" in view.kwargs:
            target_id = path_id(view.kwargs["roleId"], "roleId")
            view.target = visible(scoped_roles(organisation_id).filter(id=target_id))

        grant = view.write_grant if request.method in ("POST", "PATCH", "DELETE") else None
        if grant is not None:
            require_grant(actor, grant)
        return True
