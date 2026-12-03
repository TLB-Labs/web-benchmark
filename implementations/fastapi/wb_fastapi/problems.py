from dataclasses import asdict, dataclass

from fastapi import Request
from fastapi.responses import JSONResponse


@dataclass(frozen=True)
class FieldError:
    location: str
    pointer: str
    code: str
    detail: str = "The field is invalid."


PROBLEMS = {
    "malformed_request": (400, "Malformed request", "The request syntax or encoding is invalid."),
    "invalid_parameters": (400, "Invalid parameters", "One or more request parameters are invalid."),
    "invalid_credentials": (400, "Invalid credentials", "The email or password is incorrect."),
    "unauthenticated": (401, "Unauthenticated", "A valid bearer token is required."),
    "forbidden": (403, "Forbidden", "The action is not permitted."),
    "not_found": (404, "Not found", "The requested resource was not found."),
    "stale_version": (409, "Stale version", "The supplied version is no longer current."),
    "lifecycle_conflict": (409, "Lifecycle conflict", "The record's current state prevents this change."),
    "assignment_ineligible": (409, "Assignment ineligible", "The membership is ineligible for this assignment."),
    "budget_exceeded": (409, "Budget exceeded", "The change would exceed the project budget."),
    "schedule_overlap": (409, "Schedule overlap", "The schedule overlaps another unfinished task."),
    "duplicate_email": (409, "Duplicate email", "The email is already registered."),
    "duplicate_name": (409, "Duplicate name", "The name is already in use."),
    "duplicate_membership": (409, "Duplicate membership", "The email already has a membership in this organisation."),
    "last_administrator": (409, "Last Administrator", "The organisation must retain an active Administrator."),
    "idempotency_key_conflict": (409, "Idempotency key conflict", "The key was used with different report criteria."),
    "report_not_ready": (409, "Report not ready", "The report is not ready to download."),
    "attachment_too_large": (413, "Attachment too large", "The file exceeds 10000000 bytes."),
    "unsupported_media_type": (415, "Unsupported media type", "The request or file media type is unsupported."),
    "validation_failed": (422, "Validation failed", "One or more request fields are invalid."),
    "internal_error": (500, "Internal error", "An unexpected error occurred."),
    "service_unavailable": (503, "Service unavailable", "The service is temporarily unavailable."),
}


class Problem(Exception):
    def __init__(self, code: str, *errors: FieldError):
        super().__init__(code)
        self.code = code
        self.errors = errors


def problem_response(problem: Problem) -> JSONResponse:
    status, title, detail = PROBLEMS[problem.code]
    body = {
        "type": f"https://tlb-labs.github.io/web-benchmark/problems/{problem.code}",
        "title": title,
        "status": status,
        "detail": detail,
    }
    if problem.errors:
        errors = sorted(problem.errors, key=lambda error: (error.location, error.code, error.pointer))
        body["errors"] = [asdict(error) for error in errors]
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse(body, status, headers, media_type="application/problem+json")


def handle_problem(request: Request, problem: Problem) -> JSONResponse:
    return problem_response(problem)
