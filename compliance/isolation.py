"""Generate isolation cases from the OpenAPI operations and coverage map."""

from dataclasses import dataclass, replace
from string import Formatter

import pytest

from compliance.http import PROBLEMS, require

ABSENT_ID = "9223372036854775807"


@dataclass(frozen=True)
class Invocation:
    token: str | None
    path: dict
    payload: dict | None = None
    query: str | None = None
    authorisation: str | None = None
    raw: bytes | None = None
    media: str | None = None
    extra_headers: dict | None = None


@dataclass(frozen=True)
class IsolationCase:
    operation: str
    dimension: str
    target_parameter: str | None = None


def isolation_cases(contract, operations):
    for operation in operations:
        _, path, spec = contract.operations[operation]
        claims = contract.coverage[operation]["isolation"]
        parameters = [name for _, name, _, _ in Formatter().parse(path) if name is not None]
        dimensions = {}
        if "bearer" in claims:
            dimensions.update(dict.fromkeys(("missing_bearer", "malformed_bearer", "expired_bearer", "revoked_bearer")))
        if "organisation_membership" in claims:
            require("organisationId" in parameters, "Expected an organisation-scoped operation")
            dimensions.update(dict.fromkeys(("absent_organisation", "foreign_organisation", "invited", "suspended")))
        if "403" in spec["responses"]:
            dimensions["missing_permission"] = None
        for parameter in parameters:
            if parameter != "organisationId":
                dimensions[f"absent_{parameter}"] = parameter
                dimensions[f"foreign_{parameter}"] = parameter
        for claim in ("foreign_body_reference", "absent_parent", "foreign_parent", "invisible_record",
                      "other_requester", "lost_permission"):
            if claim in claims:
                dimensions[claim] = None

        for dimension, parameter in dimensions.items():
            yield pytest.param(
                IsolationCase(operation, dimension, parameter),
                marks=pytest.mark.wb_case("isolation", (operation, "isolation")),
                id=f"{operation}.{dimension}",
            )


def check_isolation(api, case, normal, *, actors, foreign_ids, alternatives):
    """Apply a generated denial to a valid invocation and check the wire problem."""
    dimension = case.dimension
    invocation = normal
    if dimension == "missing_bearer":
        invocation = replace(normal, token=None)
    elif dimension == "malformed_bearer":
        invocation = replace(normal, token=None, authorisation="Bearer malformed")
    elif dimension in actors:
        invocation = replace(normal, token=actors[dimension])
    elif dimension in ("absent_organisation", "foreign_organisation"):
        identifier = ABSENT_ID if dimension == "absent_organisation" else foreign_ids["organisationId"]
        invocation = replace(normal, path=normal.path | {"organisationId": identifier})
    elif case.target_parameter is not None:
        parameter = case.target_parameter
        identifier = ABSENT_ID if dimension.startswith("absent_") else foreign_ids[parameter]
        invocation = replace(normal, path=normal.path | {parameter: identifier})
    else:
        invocation = alternatives[dimension]

    status, code = (
        (401, "unauthenticated") if dimension.endswith("_bearer")
        else (403, "forbidden") if dimension == "missing_permission"
        else (404, "not_found")
    )
    problem, _ = api.operation(case.operation, status, **vars(invocation))
    require(problem["type"] == PROBLEMS + code, f"Expected the {code} problem")
    if status == 404:
        require(problem == {
            "type": PROBLEMS + "not_found", "title": "Not found", "status": 404,
            "detail": "The requested resource was not found.",
        }, "Foreign, absent and invisible resources use the same problem")
