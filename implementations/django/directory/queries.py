from django.contrib.postgres.expressions import ArraySubquery
from django.db import connection
from django.db.models import OuterRef, TextField
from django.db.models.functions import Cast, Collate

from benchmark.problems import Problem
from benchmark.wire import INTEGER_MAX, query, query_choice, query_integer

from .models import Membership, Organisation, Role, RolePermission
from .serializers import MEMBERSHIP_STATES


def grant_names(organisation_id, role_id):
    return (
        RolePermission.objects.filter(organisation_id=organisation_id, role_id=role_id)
        .order_by("permission_id")
        .values_list("permission__name", flat=True)
    )


def with_grants(rows, role_field="id"):
    return rows.annotate(
        permission_names=ArraySubquery(grant_names(OuterRef("organisation_id"), OuterRef(role_field))),
    )


def active_actor(organisation_id, user_id):
    rows = Membership.objects.filter(organisation_id=organisation_id, user_id=user_id, state="active")
    return visible(with_grants(rows, "role_id"))


def scoped_memberships(organisation_id):
    return (
        Membership.objects.filter(organisation_id=organisation_id)
        .select_related("role", "user")
        .defer("user__password_hash")
    )


def scoped_roles(organisation_id):
    return with_grants(Role.objects.filter(organisation_id=organisation_id))


def visible(rows):
    row = rows.first()
    if row is None:
        raise Problem("not_found")
    return row


def lock_organisation(organisation_id, *, shared=False):
    if shared:
        # Django's queryset lock API exposes UPDATE and NO KEY UPDATE.
        rows = Organisation.objects.raw("SELECT * FROM organisations WHERE id = %s FOR SHARE", [organisation_id])
        organisation = next(iter(rows), None)
        if organisation is None:
            raise Problem("not_found")
        return organisation
    return visible(Organisation.objects.select_for_update().filter(id=organisation_id))


def lock_email(address):
    # Both invitation creation and registration acquire this transaction
    # lock before any organisation row lock.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"directory:email:{address}",),
        )


def directory_page(request, rows, serializer, *, states=False, show_email=False):
    rules = {
        "offset": query_integer(0, INTEGER_MAX, default=0),
        "limit": query_integer(1, 100, default=25),
    }
    if states:
        rules["state"] = query_choice(MEMBERSHIP_STATES)
    parameters = query(request, **rules)
    if state := parameters.get("state"):
        rows = rows.filter(state=state)
    offset, limit = parameters["offset"], parameters["limit"]
    total = rows.count()
    page = rows.order_by("-created_at", Collate(Cast("id", TextField()), "C"))[offset:offset + limit]
    return {
        "items": serializer(page, many=True, context={"show_email": show_email}).data,
        "offset": offset,
        "limit": limit,
        "total": total,
    }
