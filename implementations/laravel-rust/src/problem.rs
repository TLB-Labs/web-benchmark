use laravel::http::{Json, Response};
use laravel::{Error, Result};
use serde::Serialize;
use serde_json::{Value, json};

#[derive(Clone, Copy, Debug)]
pub enum Problem {
    Malformed,
    Parameters,
    Credentials,
    Unauthenticated,
    Forbidden,
    NotFound,
    StaleVersion,
    Lifecycle,
    AssignmentIneligible,
    BudgetExceeded,
    ScheduleOverlap,
    DuplicateEmail,
    DuplicateName,
    DuplicateMembership,
    LastAdministrator,
    MediaType,
    AttachmentTooLarge,
    IdempotencyConflict,
    ReportNotReady,
    Validation,
    Internal,
    Unavailable,
}

impl Problem {
    fn parts(self) -> (u16, &'static str, &'static str, &'static str) {
        match self {
            Self::Malformed => (
                400,
                "malformed_request",
                "Malformed request",
                "The request syntax or encoding is invalid.",
            ),
            Self::Parameters => (
                400,
                "invalid_parameters",
                "Invalid parameters",
                "One or more request parameters are invalid.",
            ),
            Self::Credentials => (
                400,
                "invalid_credentials",
                "Invalid credentials",
                "The email or password is incorrect.",
            ),
            Self::Unauthenticated => (
                401,
                "unauthenticated",
                "Unauthenticated",
                "A valid bearer token is required.",
            ),
            Self::Forbidden => (
                403,
                "forbidden",
                "Forbidden",
                "The action is not permitted.",
            ),
            Self::NotFound => (
                404,
                "not_found",
                "Not found",
                "The requested resource was not found.",
            ),
            Self::StaleVersion => (
                409,
                "stale_version",
                "Stale version",
                "Read the current version before retrying.",
            ),
            Self::Lifecycle => (
                409,
                "lifecycle_conflict",
                "Lifecycle conflict",
                "The action is incompatible with the current lifecycle.",
            ),
            Self::AssignmentIneligible => (
                409,
                "assignment_ineligible",
                "Assignment ineligible",
                "The membership is ineligible for this assignment.",
            ),
            Self::BudgetExceeded => (
                409,
                "budget_exceeded",
                "Budget exceeded",
                "The committed value would exceed the project budget.",
            ),
            Self::ScheduleOverlap => (
                409,
                "schedule_overlap",
                "Schedule overlap",
                "The schedule overlaps an unfinished task for this assignee.",
            ),
            Self::DuplicateEmail => (
                409,
                "duplicate_email",
                "Duplicate email",
                "A user with this email is already registered.",
            ),
            Self::DuplicateName => (
                409,
                "duplicate_name",
                "Duplicate name",
                "A role with this name already exists.",
            ),
            Self::DuplicateMembership => (
                409,
                "duplicate_membership",
                "Duplicate membership",
                "The organisation already has a membership or invitation for this email.",
            ),
            Self::LastAdministrator => (
                409,
                "last_administrator",
                "Last Administrator",
                "At least one active Administrator must remain.",
            ),
            Self::AttachmentTooLarge => (
                413,
                "attachment_too_large",
                "Attachment too large",
                "The file exceeds the upload size limit.",
            ),
            Self::IdempotencyConflict => (
                409,
                "idempotency_key_conflict",
                "Idempotency key conflict",
                "This key was already used with different report criteria.",
            ),
            Self::ReportNotReady => (
                409,
                "report_not_ready",
                "Report not ready",
                "The report is not ready to download.",
            ),
            Self::MediaType => (
                415,
                "unsupported_media_type",
                "Unsupported media type",
                "The request or file media type is unsupported.",
            ),
            Self::Validation => (
                422,
                "validation_failed",
                "Validation failed",
                "One or more request fields are invalid.",
            ),
            Self::Internal => (
                500,
                "internal_error",
                "Internal error",
                "An unexpected error occurred.",
            ),
            Self::Unavailable => (
                503,
                "service_unavailable",
                "Service unavailable",
                "The service is temporarily unavailable.",
            ),
        }
    }

    pub fn with_fields(self, mut fields: Vec<Field>) -> Error {
        fields.sort_unstable();
        fields.dedup();
        Error::new(self.parts().0, Failure(self, fields))
    }

    pub fn field(
        self,
        location: &'static str,
        pointer: impl Into<String>,
        code: impl Into<String>,
    ) -> Error {
        self.with_fields(vec![Field::new(location, pointer, code)])
    }

    pub fn require(self, condition: bool) -> Result<()> {
        if condition { Ok(()) } else { Err(self.into()) }
    }
}

impl From<Problem> for Error {
    fn from(problem: Problem) -> Self {
        problem.with_fields(Vec::new())
    }
}

#[derive(Debug, PartialEq, Eq, PartialOrd, Ord, Serialize)]
pub struct Field {
    location: &'static str,
    code: String,
    pointer: String,
    detail: &'static str,
}

impl Field {
    pub fn new(
        location: &'static str,
        pointer: impl Into<String>,
        code: impl Into<String>,
    ) -> Self {
        let code = code.into();
        let detail = match code.as_str() {
            "required" => "Supply this field.",
            "unknown_field" => "This field is not declared.",
            "duplicate" => "Supply this value once.",
            "invalid_type" => "Use the declared type.",
            "out_of_range" => "Use a value within the allowed bounds.",
            "invalid_value" => "Use an allowed value.",
            "invalid_combination" => "Supply a permitted combination of fields.",
            _ => "Use the declared format.",
        };
        Self {
            location,
            code,
            pointer: pointer.into(),
            detail,
        }
    }
}

#[derive(Debug)]
struct Failure(Problem, Vec<Field>);

impl std::fmt::Display for Failure {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(self.0.parts().1)
    }
}

impl std::error::Error for Failure {}

impl Failure {
    fn response(&self) -> Response {
        let (status, code, title, detail) = self.0.parts();
        let mut value = json!({
            "type": format!("https://tlb-labs.github.io/web-benchmark/problems/{code}"),
            "title": title, "status": status, "detail": detail
        });
        if !self.1.is_empty() {
            value["errors"] = json!(self.1);
        }
        let response =
            json_response(status, value).with_header("content-type", "application/problem+json");
        if status == 401 {
            return response.with_header("www-authenticate", "Bearer");
        }
        response
    }
}

pub fn json_response(status: u16, value: Value) -> Response {
    Response::new(Json(value)).with_status(status)
}

pub fn empty(status: u16) -> Response {
    Response::default().with_status(status)
}

pub fn configure(errors: &mut laravel::errors::Errors, _: &laravel::config::Config) {
    errors.dont_report::<laravel::db::QueryError>();
    // Database and parser errors can contain input or connection information.
    errors.respond(|response, error, request| {
        if let Some(failure) = error.downcast_ref::<Failure>() {
            return failure.response();
        }
        let problem = match response.status().as_u16() {
            400 => Problem::Malformed,
            401 => Problem::Unauthenticated,
            403 => Problem::Forbidden,
            404 => Problem::NotFound,
            413 => Problem::AttachmentTooLarge,
            415 => Problem::MediaType,
            503 => Problem::Unavailable,
            status if status >= 500 => {
                tracing::error!(
                    request_id = request.id(),
                    error_type = error.type_name(),
                    "Request failed"
                );
                Problem::Internal
            }
            _ => return response,
        };
        Failure(problem, Vec::new()).response()
    });
}
