use axum::{
    Json,
    http::{HeaderValue, StatusCode, header},
    response::{IntoResponse, Response},
};
use serde::Serialize;

pub type Result<T> = std::result::Result<T, Problem>;

#[derive(Debug, Clone, Copy)]
pub enum Kind {
    MalformedRequest,
    InvalidParameters,
    InvalidCredentials,
    Unauthenticated,
    Forbidden,
    NotFound,
    StaleVersion,
    LifecycleConflict,
    AssignmentIneligible,
    BudgetExceeded,
    ScheduleOverlap,
    DuplicateEmail,
    DuplicateName,
    DuplicateMembership,
    LastAdministrator,
    UnsupportedMediaType,
    AttachmentTooLarge,
    IdempotencyKeyConflict,
    ReportNotReady,
    ValidationFailed,
    InternalError,
    ServiceUnavailable,
}

#[derive(Debug)]
pub struct Problem {
    kind: Kind,
    errors: Vec<FieldError>,
}

#[derive(Debug, Serialize)]
pub struct FieldError {
    location: &'static str,
    pointer: String,
    code: &'static str,
    detail: &'static str,
}

impl FieldError {
    pub fn new(location: &'static str, pointer: impl Into<String>, code: &'static str) -> Self {
        let detail = match code {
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
            pointer: pointer.into(),
            code,
            detail,
        }
    }
}

impl Problem {
    pub fn fields(kind: Kind, mut errors: Vec<FieldError>) -> Self {
        errors.sort_by(|a, b| {
            (a.location, a.code, &a.pointer).cmp(&(b.location, b.code, &b.pointer))
        });
        Self { kind, errors }
    }

    pub fn body_field(pointer: &str, code: &'static str) -> Self {
        Self::fields(
            Kind::ValidationFailed,
            vec![FieldError::new("body", pointer, code)],
        )
    }

    pub fn internal(operation: &'static str) -> Self {
        tracing::error!(operation, "Operation failed");
        Kind::InternalError.into()
    }

    pub fn unique_violation(error: sea_orm::DbErr, constraint: &str, kind: Kind) -> Self {
        if postgres_error(&error).and_then(|error| error.constraint()) == Some(constraint) {
            return kind.into();
        }
        error.into()
    }
}

fn postgres_error(error: &sea_orm::DbErr) -> Option<&dyn sqlx::error::DatabaseError> {
    use sea_orm::{DbErr, RuntimeErr};
    match error {
        DbErr::Exec(RuntimeErr::SqlxError(error)) | DbErr::Query(RuntimeErr::SqlxError(error)) => {
            error.as_database_error()
        }
        _ => None,
    }
}

impl From<Kind> for Problem {
    fn from(kind: Kind) -> Self {
        Self {
            kind,
            errors: Vec::new(),
        }
    }
}

impl From<sea_orm::DbErr> for Problem {
    fn from(error: sea_orm::DbErr) -> Self {
        // PostgreSQL messages and details may contain submitted values.
        let sqlstate = postgres_error(&error).and_then(|error| error.code());
        tracing::error!(
            sqlstate = sqlstate.as_deref(),
            "PostgreSQL operation failed"
        );
        Kind::InternalError.into()
    }
}

#[derive(Serialize)]
struct ProblemBody {
    #[serde(rename = "type")]
    uri: String,
    title: &'static str,
    status: u16,
    detail: &'static str,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    errors: Vec<FieldError>,
}

impl IntoResponse for Problem {
    fn into_response(self) -> Response {
        use Kind::*;
        let (status, suffix, title, detail) = match self.kind {
            MalformedRequest => (
                400,
                "malformed_request",
                "Malformed request",
                "The request syntax or encoding is invalid.",
            ),
            InvalidParameters => (
                400,
                "invalid_parameters",
                "Invalid parameters",
                "One or more request parameters are invalid.",
            ),
            InvalidCredentials => (
                400,
                "invalid_credentials",
                "Invalid credentials",
                "The email or password is incorrect.",
            ),
            Unauthenticated => (
                401,
                "unauthenticated",
                "Unauthenticated",
                "A valid bearer token is required.",
            ),
            Forbidden => (
                403,
                "forbidden",
                "Forbidden",
                "The action is not permitted.",
            ),
            NotFound => (
                404,
                "not_found",
                "Not found",
                "The requested resource was not found.",
            ),
            StaleVersion => (
                409,
                "stale_version",
                "Stale version",
                "Read the current version before retrying.",
            ),
            LifecycleConflict => (
                409,
                "lifecycle_conflict",
                "Lifecycle conflict",
                "The action is incompatible with the current lifecycle.",
            ),
            AssignmentIneligible => (
                409,
                "assignment_ineligible",
                "Assignment ineligible",
                "The membership is ineligible for this assignment.",
            ),
            BudgetExceeded => (
                409,
                "budget_exceeded",
                "Budget exceeded",
                "The committed value would exceed the project budget.",
            ),
            ScheduleOverlap => (
                409,
                "schedule_overlap",
                "Schedule overlap",
                "The schedule overlaps another unfinished task for the assignee.",
            ),
            DuplicateEmail => (
                409,
                "duplicate_email",
                "Duplicate email",
                "A user with this email is already registered.",
            ),
            DuplicateName => (
                409,
                "duplicate_name",
                "Duplicate name",
                "A role with this name already exists.",
            ),
            DuplicateMembership => (
                409,
                "duplicate_membership",
                "Duplicate membership",
                "The organisation already has a membership or invitation for this email.",
            ),
            LastAdministrator => (
                409,
                "last_administrator",
                "Last Administrator",
                "At least one active Administrator must remain.",
            ),
            AttachmentTooLarge => (
                413,
                "attachment_too_large",
                "Attachment too large",
                "The file exceeds 10000000 bytes.",
            ),
            IdempotencyKeyConflict => (
                409,
                "idempotency_key_conflict",
                "Idempotency key conflict",
                "Use a fresh key for different criteria.",
            ),
            ReportNotReady => (
                409,
                "report_not_ready",
                "Report not ready",
                "Wait for the report to become ready.",
            ),
            UnsupportedMediaType => (
                415,
                "unsupported_media_type",
                "Unsupported media type",
                "The request or file media type is unsupported.",
            ),
            ValidationFailed => (
                422,
                "validation_failed",
                "Validation failed",
                "One or more request fields are invalid.",
            ),
            InternalError => (
                500,
                "internal_error",
                "Internal error",
                "An unexpected error occurred.",
            ),
            ServiceUnavailable => (
                503,
                "service_unavailable",
                "Service unavailable",
                "The service is temporarily unavailable.",
            ),
        };
        let body = ProblemBody {
            uri: format!("https://tlb-labs.github.io/web-benchmark/problems/{suffix}"),
            title,
            status,
            detail,
            errors: self.errors,
        };
        let mut response = (
            StatusCode::from_u16(status).expect("declared status"),
            Json(body),
        )
            .into_response();
        response.headers_mut().insert(
            header::CONTENT_TYPE,
            HeaderValue::from_static("application/problem+json"),
        );
        if status == 401 {
            response
                .headers_mut()
                .insert(header::WWW_AUTHENTICATE, HeaderValue::from_static("Bearer"));
        }
        response
    }
}

pub async fn request_context(
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    use tracing::Instrument;

    let id = request
        .headers()
        .get("x-request-id")
        .and_then(|id| id.to_str().ok())
        .filter(|id| id.len() == 32 && id.bytes().all(|byte| byte.is_ascii_hexdigit()));
    let span = tracing::info_span!("request", request_id = id);
    next.run(request).instrument(span).await
}
