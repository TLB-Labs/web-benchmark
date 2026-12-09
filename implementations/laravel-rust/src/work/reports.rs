mod csv;
mod generation;

use laravel::Result;
use laravel::auth::{Authenticated, Authorizable, policy};
use laravel::axum::extract::Request;
use laravel::db::{self, Builder};
use laravel::http::Response;
use laravel::model::model;
use laravel::time::{Timestamp, civil::Date};
use serde_json::{Value, json};

use crate::clock::{command_time, instant};
use crate::directory::{Member, get_page, page_json, record};
use crate::models::User;
use crate::objects;
use crate::problem::{Problem, json_response};
use crate::wire::{
    self, Page,
    contributions::{REPORT_STATES, ReportInput},
};

use self::generation::GenerateReport;
use super::{read, required, visible_projects, write};

pub use generation::settle_failures;

#[model]
pub struct Report {
    pub id: i64,
    pub organisation_id: i64,
    pub requester_membership_id: i64,
    pub project_id: Option<i64>,
    pub from_date: Date,
    pub to_date: Date,
    pub time_zone: String,
    pub state: String,
    pub attempt_number: i32,
    pub object_key: Option<String>,
    pub finished_at: Option<Timestamp>,
    pub failure_code: Option<String>,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

impl Report {
    fn in_organisation(organisation: i64) -> Builder<Self> {
        Self::query().filter(Self::organisation_id.eq(organisation))
    }

    pub fn for_requester(actor: &Member) -> Builder<Self> {
        Self::in_organisation(actor.membership.organisation_id)
            .filter(Self::requester_membership_id.eq(actor.membership.id))
    }

    fn values(&self) -> Value {
        json!({
            "requesterId": self.requester_membership_id.to_string(),
            "projectId": self.project_id.map(|id| id.to_string()),
            "fromDate": self.from_date, "toDate": self.to_date, "timeZone": self.time_zone,
            "state": self.state,
        })
    }

    fn json(&self) -> Value {
        let mut value = self.values();
        value["id"] = json!(self.id.to_string());
        value["finishedAt"] = json!(self.finished_at.map(instant));
        value["failureCode"] = json!(self.failure_code);
        value["createdAt"] = json!(instant(self.created_at));
        value["updatedAt"] = json!(instant(self.updated_at));
        value
    }

    fn response(&self, status: u16) -> Response {
        json_response(status, self.json()).with_header(
            "location",
            format!(
                "/organisations/{}/reports/{}",
                self.organisation_id, self.id
            ),
        )
    }
}

struct ReportPolicy;

#[policy]
impl ReportPolicy {
    fn use_collection(actor: &Member) -> bool {
        actor.allows("see_reports")
    }
}

pub async fn index(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    read(user, request, |actor, request| async move {
        actor.authorize(ReportPolicy::use_collection, ()).await?;
        let (page, filters) = Page::with_filters(request.uri(), |name, value| match name {
            "state" if REPORT_STATES.contains(&value) => Ok(()),
            "state" => Err("invalid_value"),
            _ => Err("unknown_field"),
        })?;
        let mut query = Report::for_requester(&actor);
        if let Some(state) = filters.get("state") {
            query = query.filter(Report::state.eq(state));
        }
        let (rows, total) = get_page(query, &page).await?;
        Ok(json_response(
            200,
            page_json(rows.iter().map(Report::json).collect(), page, total),
        ))
    })
    .await
}

pub async fn create(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    write(user, request, |actor, request| async move {
        actor.authorize(ReportPolicy::use_collection, ()).await?;
        let input = ReportInput::read(request).await?;
        if let Some(project) = input.project {
            required(visible_projects(&actor), project).await?;
        }
        let ReportInput {
            key,
            from,
            to,
            project,
        } = input;
        let organisation = actor.membership.organisation_id;
        let requester = actor.membership.id;
        let now = command_time();
        let inserted = db::query!(
            "INSERT INTO reports (organisation_id, requester_membership_id, idempotency_key,
                                  from_date, to_date, project_id, time_zone, created_at, updated_at)
            SELECT id, {requester}, CAST({key} AS text)::uuid, {from}, {to},
                   {project}, time_zone, {now}, {now} FROM organisations WHERE id = {organisation}
            ON CONFLICT (organisation_id, requester_membership_id, idempotency_key) DO NOTHING
            RETURNING id"
        )
        .scalar::<i64>()
        .await?;
        let Some(id) = inserted else {
            let report = Report::for_requester(&actor)
                .filter(db::raw!("idempotency_key = CAST({key} AS text)::uuid"))
                .first()
                .await?
                .ok_or(Problem::Internal)?;
            Problem::IdempotencyConflict.require(
                report.from_date == from && report.to_date == to && report.project_id == project,
            )?;
            return Ok(report.response(200));
        };
        let report = required(Report::for_requester(&actor), id).await?;
        record(
            &actor.membership,
            "requested",
            "report",
            id,
            now,
            (None, Some(report.values())),
        )
        .await?;
        GenerateReport { organisation, id }.dispatch().await?;
        Ok(report.response(202))
    })
    .await
}

async fn target(actor: &Member, id: i64) -> Result<Report> {
    Problem::NotFound.require(actor.allows("see_reports"))?;
    required(Report::for_requester(actor), id).await
}

pub async fn show(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    read(user, request, |actor, request| async move {
        let report = target(&actor, wire::path_id(request.uri(), 4, "reportId")?).await?;
        wire::no_query(request.uri())?;
        Ok(json_response(200, report.json()))
    })
    .await
}

pub async fn download(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    let report = read(user, request, |actor, request| async move {
        let report = target(&actor, wire::path_id(request.uri(), 4, "reportId")?).await?;
        wire::no_query(request.uri())?;
        Ok(report)
    })
    .await?;
    let key = report.object_key.ok_or(Problem::ReportNotReady)?;
    objects::download(
        &key,
        "text/csv; charset=utf-8",
        &format!("attachment; filename=\"report-{}.csv\"", report.id),
        None,
    )
    .await
}
