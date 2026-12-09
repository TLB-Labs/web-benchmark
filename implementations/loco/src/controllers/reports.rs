use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, StatusCode, Uri},
    response::Response,
    routing::get,
};
use chrono::NaiveDate;
use loco_rs::{app::AppContext, controller::Routes};
use sea_orm::{
    ColumnTrait, DatabaseTransaction, EntityTrait, QueryFilter, QueryOrder, Select, SelectExt, Set,
    sea_query::{Expr, OnConflict},
};
use serde_json::{Value, json};
use uuid::{Uuid, Version};

use crate::{
    activity::Activity,
    auth::SignedIn,
    directory, jobs,
    models::{project, report},
    objects,
    problem::{FieldError, Kind, Problem, Result},
    reports::{self, ReportJob},
    repository, responses,
    wire::{self, Fields, Page, PageQuery},
    work,
};

pub fn routes() -> Routes {
    Routes::new()
        .add(
            "/organisations/{organisationId}/reports",
            get(index).post(create),
        )
        .add(
            "/organisations/{organisationId}/reports/{reportId}",
            get(show),
        )
        .add(
            "/organisations/{organisationId}/reports/{reportId}/download",
            get(download),
        )
}

fn owned(organisation: i64, requester: i64) -> Select<report::Entity> {
    report::Entity::find()
        .filter(report::Column::OrganisationId.eq(organisation))
        .filter(report::Column::RequesterMembershipId.eq(requester))
}

fn location(row: &report::Model) -> String {
    format!("/organisations/{}/reports/{}", row.organisation_id, row.id)
}

fn values(row: &report::Model) -> Value {
    json!({
        "requesterId": row.requester_membership_id.to_string(), "fromDate": row.from_date,
        "toDate": row.to_date, "projectId": row.project_id.map(|id| id.to_string()),
        "timeZone": row.time_zone, "state": row.state,
    })
}

fn render(row: &report::Model) -> Value {
    let mut body = values(row);
    body["finishedAt"] = json!(row.finished_at.map(responses::instant));
    body["failureCode"] = json!(row.failure_code);
    responses::record(row.id, row.created_at, row.updated_at, body)
}

fn idempotency_key(headers: &HeaderMap) -> Result<Uuid> {
    let mut values = headers.get_all("Idempotency-Key").iter();
    let result = match values.next() {
        None => Err("required"),
        Some(value) if values.next().is_some() || value.as_bytes().contains(&b',') => {
            Err("duplicate")
        }
        Some(value) => value
            .to_str()
            .ok()
            .and_then(|text| {
                Uuid::parse_str(text).ok().filter(|key| {
                    key.get_version() == Some(Version::Random)
                        && key.get_variant() == uuid::Variant::RFC4122
                        && key.to_string() == text
                })
            })
            .ok_or("invalid_format"),
    };
    result.map_err(|code| {
        Problem::fields(
            Kind::InvalidParameters,
            vec![FieldError::new("header", "Idempotency-Key", code)],
        )
    })
}

struct Criteria {
    from: NaiveDate,
    to: NaiveDate,
    project: Option<i64>,
}

impl Criteria {
    fn read(value: Value) -> Result<Self> {
        let mut fields = Fields::new(value)?;
        let from = fields.required("fromDate", work::inputs::calendar_date);
        let to = fields.required("toDate", work::inputs::calendar_date);
        let project = fields
            .optional("projectId", |value| wire::nullable(value, wire::record_id))
            .flatten();
        fields.finish()?;
        let from = from.expect("validated fromDate");
        let to = to.expect("validated toDate");
        let days = (to - from).num_days();
        if days < 0 {
            return Err(Problem::body_field("/toDate", "invalid_combination"));
        }
        if days > 365 {
            return Err(Problem::body_field("/toDate", "out_of_range"));
        }
        Ok(Self { from, to, project })
    }
}

async fn create(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let organisation = super::organisation_id(request.uri())?;
    let (tx, owner, access) = super::begin_write(&ctx.db, organisation, &actor).await?;
    access.require("see_reports")?;
    wire::no_query(request.uri())?;
    let key = idempotency_key(request.headers())?;
    let criteria = Criteria::read(wire::json(request).await?)?;
    if let Some(project) = criteria.project
        && !work::visible_projects(&access)
            .filter(project::Column::Id.eq(project))
            .exists(&tx)
            .await?
    {
        return Err(Kind::NotFound.into());
    }
    let requester = access.membership.id;
    let at = repository::command_time();
    let mut inserted = report::Entity::insert(report::ActiveModel {
        organisation_id: Set(organisation),
        requester_membership_id: Set(requester),
        project_id: Set(criteria.project),
        idempotency_key: Set(key),
        from_date: Set(criteria.from),
        to_date: Set(criteria.to),
        time_zone: Set(owner.time_zone),
        state: Set("queued".into()),
        attempt_number: Set(0),
        created_at: Set(at),
        updated_at: Set(at),
        ..Default::default()
    })
    .on_conflict(
        OnConflict::columns([
            report::Column::OrganisationId,
            report::Column::RequesterMembershipId,
            report::Column::IdempotencyKey,
        ])
        .do_nothing()
        .to_owned(),
    )
    .exec_with_returning_many(&tx)
    .await?;
    let Some(row) = inserted.pop() else {
        let row = owned(organisation, requester)
            .filter(report::Column::IdempotencyKey.eq(key))
            .one(&tx)
            .await?
            .ok_or_else(|| Problem::internal("read conflicting report"))?;
        if (row.from_date, row.to_date, row.project_id)
            != (criteria.from, criteria.to, criteria.project)
        {
            return Err(Kind::IdempotencyKeyConflict.into());
        }
        tx.commit().await?;
        return Ok(responses::located(
            StatusCode::OK,
            location(&row),
            render(&row),
        ));
    };
    Activity::new(&tx, organisation, requester, at)
        .report_requested(row.id, values(&row))
        .await?;
    tx.commit().await?;
    jobs::request_report(
        &ctx,
        ReportJob {
            organisation,
            report: row.id,
        },
    )
    .await;
    Ok(responses::located(
        StatusCode::ACCEPTED,
        location(&row),
        render(&row),
    ))
}

async fn index(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    let organisation = super::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    access.require("see_reports")?;
    let (page, filters) = PageQuery::with_filters(
        &uri,
        &[("state", |state| {
            wire::choice(json!(state), &["queued", "running", "ready", "failed"]).map(|_| ())
        })],
    )?;
    let mut query = owned(organisation, access.membership.id);
    if let Some(state) = filters.get("state") {
        query = query.filter(report::Column::State.eq(state));
    }
    let (query, total) = work::count_page(&tx, query, &page).await?;
    let rows = query
        .order_by_desc(report::Column::CreatedAt)
        .order_by_asc(Expr::cust(r#"reports.id::text COLLATE "C""#))
        .all(&tx)
        .await?;
    tx.commit().await?;
    Ok(Json(page.page(rows.iter().map(render).collect(), total)))
}

async fn target(tx: &DatabaseTransaction, actor: SignedIn, uri: &Uri) -> Result<report::Model> {
    let organisation = super::organisation_id(uri)?;
    let access = directory::access(tx, organisation, actor.user_id).await?;
    if !access.allows("see_reports") {
        return Err(Kind::NotFound.into());
    }
    let id = wire::path_id(uri, 4, "reportId")?;
    let row = owned(organisation, access.membership.id)
        .filter(report::Column::Id.eq(id))
        .one(tx)
        .await?
        .ok_or(Kind::NotFound)?;
    wire::no_query(uri)?;
    Ok(row)
}

async fn show(State(ctx): State<AppContext>, actor: SignedIn, uri: Uri) -> Result<Json<Value>> {
    let tx = repository::snapshot(&ctx.db).await?;
    let row = target(&tx, actor, &uri).await?;
    tx.commit().await?;
    Ok(Json(render(&row)))
}

async fn download(State(ctx): State<AppContext>, actor: SignedIn, uri: Uri) -> Result<Response> {
    let tx = repository::snapshot(&ctx.db).await?;
    let row = target(&tx, actor, &uri).await?;
    let key = row.object_key.as_deref().ok_or(Kind::ReportNotReady)?;
    tx.commit().await?;
    objects::download(
        &ctx,
        key,
        reports::MEDIA_TYPE,
        format!("attachment; filename=\"report-{}.csv\"", row.id),
        None,
    )
    .await
}
