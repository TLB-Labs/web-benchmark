import logging

from django.db import InterfaceError, OperationalError
from django.http import Http404, JsonResponse
from kombu.exceptions import OperationalError as BrokerError
from psycopg_pool import PoolTimeout, TooManyRequests
from rest_framework import exceptions
from rest_framework.response import Response


LOGGER = logging.getLogger(__name__)
MEDIA_TYPE = "application/problem+json"
PREFIX = "https://tlb-labs.github.io/web-benchmark/problems/"
PROBLEMS = {
    "malformed_request": (400, "Malformed request", "The request syntax or encoding is invalid."),
    "invalid_parameters": (400, "Invalid parameters", "One or more request parameters are invalid."),
    "invalid_credentials": (400, "Invalid credentials", "The email or password is incorrect."),
    "unauthenticated": (401, "Unauthenticated", "A valid bearer token is required."),
    "forbidden": (403, "Forbidden", "The action is not permitted."),
    "not_found": (404, "Not found", "The requested resource was not found."),
    "method_not_allowed": (405, "Method not allowed", "The method is not supported on this path."),
    "stale_version": (409, "Stale version", "Read the current version before retrying."),
    "lifecycle_conflict": (409, "Lifecycle conflict", "The current record state does not allow this change."),
    "budget_exceeded": (409, "Budget exceeded", "The change would exceed the project budget."),
    "schedule_overlap": (409, "Schedule overlap", "The proposed schedule overlaps an unfinished task."),
    "assignment_ineligible": (409, "Assignment ineligible", "The membership is not eligible for this assignment."),
    "duplicate_email": (409, "Duplicate email", "The email is already registered."),
    "duplicate_name": (409, "Duplicate name", "The name is already in use."),
    "duplicate_membership": (409, "Duplicate membership", "The organisation already has a membership for this email."),
    "last_administrator": (409, "Last Administrator", "The organisation must retain an active Administrator."),
    "idempotency_key_conflict": (409, "Idempotency key conflict", "The key has already been used with different criteria."),
    "report_not_ready": (409, "Report not ready", "The report is not ready to download."),
    "attachment_too_large": (413, "Attachment too large", "The file exceeds 10000000 bytes."),
    "unsupported_media_type": (415, "Unsupported media type", "The request or file media type is unsupported."),
    "validation_failed": (422, "Validation failed", "One or more request fields are invalid."),
    "internal_error": (500, "Internal error", "An unexpected error occurred."),
    "service_unavailable": (503, "Service unavailable", "The service is temporarily unavailable."),
}
FIELD_DETAILS = {
    "required": "Supply this field.",
    "unknown_field": "This field is not supported.",
    "duplicate": "Supply this value only once.",
    "invalid_type": "The value has the wrong type.",
    "invalid_format": "The value has an invalid format.",
    "out_of_range": "The value is outside the allowed bounds.",
    "invalid_value": "The value is not supported.",
    "invalid_combination": "The supplied fields cannot be used together.",
}


def violation(location, pointer, code):
    return {"location": location, "pointer": pointer, "code": code, "detail": FIELD_DETAILS[code]}


class Problem(exceptions.APIException):
    def __init__(self, code, errors=None):
        self.code = code
        self.status_code, title, detail = PROBLEMS[code]
        self.payload = {"type": PREFIX + code, "title": title, "status": self.status_code, "detail": detail}
        if errors is not None:
            self.payload["errors"] = sorted(errors, key=lambda e: (e["location"], e["code"], e["pointer"]))
        super().__init__(detail, code)


def exception_handler(exc, context, *, response_type=Response):
    headers = {}
    match exc:
        case Problem():
            problem = exc
        case exceptions.NotAuthenticated() | exceptions.AuthenticationFailed():
            problem = Problem("unauthenticated")
        case exceptions.PermissionDenied():
            problem = Problem("forbidden")
        case exceptions.NotFound() | Http404():
            problem = Problem("not_found")
        case exceptions.MethodNotAllowed():
            problem = Problem("method_not_allowed")
        case exceptions.ParseError():
            problem = Problem("malformed_request")
        case exceptions.UnsupportedMediaType():
            problem = Problem("unsupported_media_type")
        case OperationalError() | InterfaceError() | PoolTimeout() | TooManyRequests() | BrokerError():
            problem = Problem("service_unavailable")
        case _:
            problem = Problem("internal_error")
    if problem.status_code >= 500:
        LOGGER.error("Request failed", extra={"event": problem.code, "error_type": type(exc).__name__})
    if problem.status_code == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return response_type(problem.payload, status=problem.status_code, headers=headers, content_type=MEDIA_TYPE)


def django_problem(code):
    problem = Problem(code)
    return JsonResponse(problem.payload, status=problem.status_code, content_type=MEDIA_TYPE)


def bad_request(request, exception):
    return django_problem("malformed_request")


def not_found(request, exception):
    return django_problem("not_found")


def server_error(request):
    return django_problem("internal_error")
