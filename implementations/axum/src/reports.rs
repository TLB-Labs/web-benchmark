mod generation;

pub use generation::{Outcome, generate, publish, start};

use std::sync::LazyLock;

use axum::{
    Json, Router,
    extract::{Request, State},
    http::{HeaderMap, StatusCode, Uri, header},
    response::{IntoResponse, Response},
    routing::get,
};
use chrono::{DateTime, NaiveDate, Utc};
use regex::Regex;
use serde_json::{Value, json};
use sqlx::{FromRow, PgConnection};

use crate::{
    AppState,
    auth::SignedIn,
    db::{Change, Record},
    directory::Access,
    jobs::{self, Job},
    objects,
    problem::{FieldError, Kind, Problem, Result},
    wire::{self, Fields, Page, PageQuery},
    work::{self, input, projects},
};

pub const STATES: &[&str] = &["queued", "running", "ready", "failed"];
pub const MEDIA_TYPE: &str = "text/csv; charset=utf-8";

pub fn routes() -> Router<AppState> {
    Router::new()
        .route(
            "/organisations/{organisationId}/reports",
            get(list).post(request),
        )
        .route(
            "/organisations/{organisationId}/reports/{reportId}",
            get(get_report),
        )
        .route(
            "/organisations/{organisationId}/reports/{reportId}/download",
            get(download),
        )
}

#[derive(FromRow)]
pub struct Report {
    #[sqlx(flatten)]
    record: Record,
    organisation_id: i64,
    requester_membership_id: i64,
    project_id: Option<i64>,
    from_date: NaiveDate,
    to_date: NaiveDate,
    time_zone: String,
    state: String,
    attempt_number: i32,
    object_key: Option<String>,
    finished_at: Option<DateTime<Utc>>,
    failure_code: Option<String>,
}

impl Report {
    fn values(&self) -> Value {
        json!({
            "requesterId": self.requester_membership_id.to_string(),
            "projectId": self.project_id.map(|id| id.to_string()),
            "fromDate": self.from_date, "toDate": self.to_date, "timeZone": self.time_zone,
            "state": self.state,
        })
    }

    fn render(&self) -> Value {
        let mut value = self.values();
        value.as_object_mut().expect("report object").extend(
            json!(self.record)
                .as_object()
                .expect("record object")
                .clone(),
        );
        value["finishedAt"] = work::instant(self.finished_at);
        value["failureCode"] = json!(self.failure_code);
        value
    }

    fn acceptance(&self, status: StatusCode) -> Response {
        let location = format!(
            "/organisations/{}/reports/{}",
            self.organisation_id, self.record.id
        );
        (status, [(header::LOCATION, location)], Json(self.render())).into_response()
    }

    pub fn attempt_number(&self) -> i32 {
        self.attempt_number
    }
}

fn idempotency_key(headers: &HeaderMap) -> Result<String> {
    static KEY: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z")
            .expect("key format")
    });
    let mut values = headers.get_all("Idempotency-Key").iter();
    let validated = match values.next() {
        None => Err("required"),
        Some(value) if values.next().is_some() || value.as_bytes().contains(&b',') => {
            Err("duplicate")
        }
        Some(value) => value
            .to_str()
            .ok()
            .filter(|key| KEY.is_match(key))
            .ok_or("invalid_format"),
    };
    validated.map(str::to_owned).map_err(|code| {
        Problem::fields(
            Kind::InvalidParameters,
            vec![FieldError::new("header", "Idempotency-Key", code)],
        )
    })
}

async fn request(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let (mut tx, access) = work::write_scope(&state, &actor, request.uri()).await?;
    access.require("see_reports")?;
    let key = idempotency_key(request.headers())?;
    let mut fields = Fields::new(work::body(request).await?)?;
    let from = fields.required("fromDate", input::date);
    let to = fields.required("toDate", input::date);
    let project = fields
        .optional("projectId", wire::nullable(wire::record_id))
        .flatten();
    fields.finish()?;
    let (from, to) = (from.expect("validated date"), to.expect("validated date"));
    let days = to.signed_duration_since(from).num_days();
    if days < 0 {
        return Err(Problem::body_field("/toDate", "invalid_combination"));
    }
    if days > 365 {
        return Err(Problem::body_field("/toDate", "out_of_range"));
    }
    if let Some(project) = project {
        projects::find(&mut tx, &access, project).await?;
    }
    let activity = access.activity();
    let inserted: Option<Report> = sqlx::query_as(
        "INSERT INTO reports (organisation_id, requester_membership_id, project_id,
         idempotency_key, from_date, to_date, time_zone, created_at, updated_at)
         SELECT id, $2, $3, $4::text::uuid, $5, $6, time_zone, $7, $7 FROM organisations WHERE id = $1
         ON CONFLICT (organisation_id, requester_membership_id, idempotency_key) DO NOTHING
         RETURNING *",
    )
    .bind(access.organisation_id)
    .bind(access.id)
    .bind(project)
    .bind(&key)
    .bind(from)
    .bind(to)
    .bind(activity.at)
    .fetch_optional(&mut *tx)
    .await?;
    let Some(report) = inserted else {
        let report: Report = sqlx::query_as(
            "SELECT * FROM reports WHERE organisation_id = $1
             AND requester_membership_id = $2 AND idempotency_key = $3::text::uuid",
        )
        .bind(access.organisation_id)
        .bind(access.id)
        .bind(&key)
        .fetch_one(&mut *tx)
        .await?;
        if (report.from_date, report.to_date, report.project_id) != (from, to, project) {
            return Err(Kind::IdempotencyKeyConflict.into());
        }
        tx.commit().await?;
        return Ok(report.acceptance(StatusCode::OK));
    };
    let id = report.record.id;
    activity
        .record(&mut tx, "report", id, Change::Requested(report.values()))
        .await?;
    jobs::enqueue(
        &mut tx,
        Job::Report {
            organisation: access.organisation_id,
            id,
        },
    )
    .await?;
    tx.commit().await?;
    Ok(report.acceptance(StatusCode::ACCEPTED))
}

async fn list(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    let (mut tx, access) = work::read_scope(&state, &actor, &uri).await?;
    access.require("see_reports")?;
    let (pagination, filters) = PageQuery::with_filters(
        &uri,
        &[("state", |state| input::query_choice(state, STATES))],
    )?;
    let rows = work::page::<Report>(
        &mut tx,
        &pagination,
        "SELECT * ",
        |query| {
            query
                .push("FROM reports WHERE organisation_id = ")
                .push_bind(access.organisation_id)
                .push(" AND requester_membership_id = ")
                .push_bind(access.id);
            if let Some(state) = filters.get("state") {
                query.push(" AND state = ").push_bind(state.clone());
            }
        },
        " ORDER BY created_at DESC, id::text COLLATE \"C\"",
    )
    .await?;
    tx.commit().await?;
    Ok(Json(rows.map(|report| report.render())))
}

async fn target(conn: &mut PgConnection, access: &Access, uri: &Uri) -> Result<Report> {
    let id = wire::path_id(uri, 4, "reportId")?;
    if !access.grants("see_reports") {
        return Err(Kind::NotFound.into());
    }
    let report = sqlx::query_as("SELECT * FROM reports WHERE organisation_id = $1 AND requester_membership_id = $2 AND id = $3")
        .bind(access.organisation_id).bind(access.id).bind(id)
        .fetch_optional(conn).await?.ok_or(Kind::NotFound)?;
    wire::no_query(uri)?;
    Ok(report)
}

async fn get_report(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Value>> {
    let (mut tx, access) = work::read_scope(&state, &actor, &uri).await?;
    let report = target(&mut tx, &access, &uri).await?;
    tx.commit().await?;
    Ok(Json(report.render()))
}

async fn download(State(state): State<AppState>, actor: SignedIn, uri: Uri) -> Result<Response> {
    let (mut tx, access) = work::read_scope(&state, &actor, &uri).await?;
    let report = target(&mut tx, &access, &uri).await?;
    tx.commit().await?;
    let key = report.object_key.ok_or(Kind::ReportNotReady)?;
    let disposition = format!("attachment; filename=\"report-{}.csv\"", report.record.id);
    objects::download(&state.objects, &key, MEDIA_TYPE, &disposition).await
}
