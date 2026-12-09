from django.db import connection, transaction
from django.http import JsonResponse
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from benchmark.clock import instant
from benchmark.problems import Problem, exception_handler
from benchmark.wire import INTEGER_MAX, body, query, query_integer

from . import serializers, services
from .authentication import issue_token, verify_password
from .models import Membership, Organisation
from .permissions import OrganisationAccess, require_delegable
from .queries import directory_page, grant_names, scoped_memberships, scoped_roles, visible, with_grants


class TransactionalView(APIView):
    transaction_methods = ("GET", "HEAD", "POST", "PATCH", "DELETE", "OPTIONS")

    def dispatch(self, request, *args, **kwargs):
        if request.method not in self.transaction_methods:
            return super().dispatch(request, *args, **kwargs)
        try:
            with transaction.atomic():
                if request.method in ("GET", "HEAD"):
                    with connection.cursor() as cursor:
                        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                response = super().dispatch(request, *args, **kwargs)
                if getattr(response, "exception", False):
                    transaction.set_rollback(True)
                return response
        except Exception as exc:
            response = exception_handler(exc, {})
            return JsonResponse(response.data, status=response.status_code, headers=response.headers)


class OrganisationView(TransactionalView):
    permission_classes = [IsAuthenticated, OrganisationAccess]
    organisation_lock_methods = ("POST", "PATCH", "DELETE")
    organisation_lock_shared = False
    write_grant = None


class WorkWriteView(OrganisationView):
    organisation_lock_shared = True


class RegistrationView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        query(request)
        data = body(request, serializers.Registration)
        user = services.register_user(**data)
        return Response({"user": serializers.UserRepresentation(user).data}, status=201)


class SessionView(APIView):
    def get_authenticators(self):
        return [] if self.request.method == "POST" else super().get_authenticators()

    def get_permissions(self):
        return [AllowAny()] if self.request.method == "POST" else super().get_permissions()

    def post(self, request):
        query(request)
        credentials = body(request, serializers.Credentials)
        user = services.find_user(credentials["email"])
        if not verify_password(user, credentials["password"]):
            raise Problem("invalid_credentials")
        encoded, token = issue_token(user)
        return Response({"accessToken": encoded, "tokenType": "Bearer", "expiresAt": instant(token.expires_at)})

    def delete(self, request):
        query(request)
        request.auth.delete()
        return Response(status=204)


class MeView(APIView):
    def get(self, request):
        query(request)
        return Response(serializers.UserRepresentation(request.user).data)


class MyMembershipsView(TransactionalView):
    def get(self, request):
        memberships = with_grants(
            Membership.objects.filter(user_id=request.user.id).select_related("organisation", "role", "user")
            .defer("user__password_hash"),
            "role_id",
        )
        return Response(directory_page(request, memberships, serializers.MyMembershipRepresentation, states=True))


class OrganisationDetail(OrganisationView):
    write_grant = "update_organisation"

    def get(self, request, organisationId):
        query(request)
        organisation = visible(Organisation.objects.filter(id=self.actor.organisation_id))
        return Response(serializers.OrganisationRepresentation(organisation).data)

    def patch(self, request, organisationId):
        query(request)
        data = body(request, serializers.OrganisationPatch)
        services.change_organisation(self.actor, self.organisation, **data)
        return Response(serializers.OrganisationRepresentation(self.organisation).data)


class Memberships(OrganisationView):
    write_grant = "manage_memberships"
    # Invitation creation takes the email lock first, after body validation.
    organisation_lock_methods = ()

    def get(self, request, organisationId):
        return Response(directory_page(
            request, scoped_memberships(self.actor.organisation_id), serializers.MembershipRepresentation,
            states=True, show_email="manage_memberships" in self.actor.permission_names,
        ))

    def post(self, request, organisationId):
        query(request)
        data = body(request, serializers.MembershipCreate)
        member = services.add_membership(self.actor, **data)
        return Response(
            serializers.MembershipRepresentation(member, context={"show_email": True}).data,
            status=201, headers={"Location": f"/organisations/{member.organisation_id}/memberships/{member.id}"},
        )


class MembershipDetail(OrganisationView):
    write_grant = "manage_memberships"

    def patch(self, request, organisationId, membershipId):
        member = self.target
        require_delegable(self.actor, grant_names(member.organisation_id, member.role_id))
        query(request)
        data = body(request, serializers.MembershipPatch)
        services.change_membership(self.actor, member, **data)
        if member.id == self.actor.id and member.state != "active":
            return Response(status=204)
        grants = (
            grant_names(member.organisation_id, member.role_id)
            if member.id == self.actor.id else self.actor.permission_names
        )
        return Response(serializers.MembershipRepresentation(
            member, context={"show_email": "manage_memberships" in grants},
        ).data)


class Roles(OrganisationView):
    write_grant = "manage_roles"

    def get(self, request, organisationId):
        return Response(directory_page(
            request, scoped_roles(self.actor.organisation_id), serializers.RoleRepresentation,
        ))

    def post(self, request, organisationId):
        query(request)
        data = body(request, serializers.RoleCreate)
        role = services.add_role(self.actor, **data)
        return Response(
            serializers.RoleRepresentation(role).data,
            status=201, headers={"Location": f"/organisations/{role.organisation_id}/roles/{role.id}"},
        )


class RoleDetail(OrganisationView):
    write_grant = "manage_roles"

    def patch(self, request, organisationId, roleId):
        role = self.target
        require_delegable(self.actor, role.permission_names)
        query(request)
        data = body(request, serializers.RolePatch)
        services.change_role(self.actor, role, **data)
        return Response(serializers.RoleRepresentation(role).data)

    def delete(self, request, organisationId, roleId):
        role = self.target
        require_delegable(self.actor, role.permission_names)
        data = query(request, version=query_integer(1, INTEGER_MAX))
        services.remove_role(self.actor, role, **data)
        return Response(status=204)
