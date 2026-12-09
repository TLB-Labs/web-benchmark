use axum::{
    Router,
    extract::Request,
    http::{StatusCode, Uri},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use chrono::{DateTime, NaiveDate, SecondsFormat, Utc};
use serde_json::{Value, json};
use sqlx::{FromRow, PgConnection, Postgres, QueryBuilder, Transaction};

use crate::{
    AppState,
    auth::SignedIn,
    db,
    directory::Access,
    problem::{Kind, Result},
    wire::{self, Page, PageQuery},
};

pub(crate) mod activity;
mod contributions;
mod customers;
mod dashboard;
pub(crate) mod input;
pub(crate) mod orders;
pub(crate) mod projects;
pub(crate) mod tasks;

// These expressions use the task alias t and match the canonical integer rounding rule.
macro_rules! estimated_value {
    () => {
        "((t.estimated_minutes * t.hourly_rate_minor + 30) / 60)"
    };
}
macro_rules! actual_value {
    () => {
        "((t.actual_minutes * t.hourly_rate_minor + 30) / 60)"
    };
}
pub(crate) use {actual_value, estimated_value};

pub fn routes() -> Router<AppState> {
    Router::new()
        .merge(contributions::routes())
        .route(
            "/organisations/{organisationId}/activity-log",
            get(activity::list),
        )
        .route(
            "/organisations/{organisationId}/dashboard",
            get(dashboard::get),
        )
        .route(
            "/organisations/{organisationId}/customers",
            get(customers::list).post(customers::create),
        )
        .route(
            "/organisations/{organisationId}/customers/{customerId}",
            get(customers::get).patch(customers::update),
        )
        .route(
            "/organisations/{organisationId}/projects",
            get(projects::list).post(projects::create),
        )
        .route(
            "/organisations/{organisationId}/projects/{projectId}",
            get(projects::get).patch(projects::update),
        )
        .route(
            "/organisations/{organisationId}/work-orders",
            get(orders::list).post(orders::create),
        )
        .route(
            "/organisations/{organisationId}/work-orders/{workOrderId}",
            get(orders::get).patch(orders::update),
        )
        .route(
            "/organisations/{organisationId}/work-orders/{workOrderId}/transitions",
            post(orders::transition),
        )
        .route(
            "/organisations/{organisationId}/work-orders/{workOrderId}/tasks",
            get(tasks::list).post(tasks::create),
        )
        .route(
            "/organisations/{organisationId}/tasks/{taskId}",
            get(tasks::get).patch(tasks::update).delete(tasks::delete),
        )
        .route(
            "/organisations/{organisationId}/tasks/{taskId}/transitions",
            post(tasks::transition),
        )
}

pub(crate) async fn read_scope(
    state: &AppState,
    actor: &SignedIn,
    uri: &Uri,
) -> Result<(Transaction<'static, Postgres>, Access)> {
    let mut tx = db::read_snapshot(&state.db).await?;
    let access = Access::from_path(&mut tx, actor, uri).await?;
    Ok((tx, access))
}

pub(crate) async fn write_scope(
    state: &AppState,
    actor: &SignedIn,
    uri: &Uri,
) -> Result<(Transaction<'static, Postgres>, Access)> {
    let mut tx = state.db.begin().await?;
    let organisation = wire::path_id(uri, 2, "organisationId")?;
    sqlx::query_scalar::<_, i64>(
        "SELECT id FROM organisations WHERE id = $1 AND EXISTS (
            SELECT 1 FROM memberships WHERE organisation_id = $1 AND user_id = $2 AND state = 'active'
         ) FOR SHARE",
    )
    .bind(organisation)
    .bind(actor.user_id)
    .fetch_optional(&mut *tx)
    .await?
    .ok_or(Kind::NotFound)?;
    let access = Access::resolve(&mut tx, actor, organisation).await?;
    Ok((tx, access))
}

type Query = QueryBuilder<Postgres>;

// Check ownership or assignment when the caller already has a work order ID.
pub(crate) fn visible_order(query: &mut Query, access: &Access) {
    if !access.grants("see_all_work") {
        query
            .push(" AND (w.owner_membership_id = ")
            .push_bind(access.id);
        query.push(" OR EXISTS (SELECT 1 FROM tasks assigned
                     WHERE assigned.organisation_id = w.organisation_id AND assigned.work_order_id = w.id
                     AND assigned.assignee_membership_id = ").push_bind(access.id).push("))");
    }
}

// Let PostgreSQL start set reads with the member's indexed owner and assignee
// lookups. A correlated assignment check would run for each candidate order.
pub(crate) fn restrict_to_visible_orders(query: &mut Query, access: &Access) {
    if !access.grants("see_all_work") {
        query
            .push(
                " AND w.id IN (SELECT owned.id FROM work_orders owned
                WHERE owned.organisation_id = ",
            )
            .push_bind(access.organisation_id)
            .push(" AND owned.owner_membership_id = ")
            .push_bind(access.id)
            .push(
                " UNION SELECT assigned.work_order_id FROM tasks assigned
                WHERE assigned.organisation_id = ",
            )
            .push_bind(access.organisation_id)
            .push(" AND assigned.assignee_membership_id = ")
            .push_bind(access.id)
            .push(")");
    }
}

fn visible_project(query: &mut Query, access: &Access) {
    if !access.grants("see_all_work") {
        query.push(
            " AND EXISTS (SELECT 1 FROM work_orders w
                    WHERE w.organisation_id = p.organisation_id AND w.project_id = p.id",
        );
        restrict_to_visible_orders(query, access);
        query.push(")");
    }
}

fn visible_customer(query: &mut Query, access: &Access) {
    if !access.grants("see_all_work") {
        query.push(
            " AND EXISTS (SELECT 1 FROM projects p
                    WHERE p.organisation_id = c.organisation_id AND p.customer_id = c.id",
        );
        visible_project(query, access);
        query.push(")");
    }
}

pub(crate) async fn page<T>(
    conn: &mut PgConnection,
    page: &PageQuery,
    selection: &'static str,
    from_where: impl Fn(&mut Query),
    order: &'static str,
) -> Result<Page<T>>
where
    T: for<'r> FromRow<'r, sqlx::postgres::PgRow> + Send + Unpin,
{
    let mut count = Query::new("SELECT count(*) ");
    from_where(&mut count);
    let total = count.build_query_scalar().fetch_one(&mut *conn).await?;

    let mut rows = Query::new(selection);
    from_where(&mut rows);
    rows.push(order)
        .push(" OFFSET ")
        .push_bind(page.offset)
        .push(" LIMIT ")
        .push_bind(page.limit);
    let items = rows.build_query_as().fetch_all(conn).await?;
    Ok(page.page(items, total))
}

fn search_pattern(value: &str) -> String {
    let mut pattern = String::from("%");
    for ch in value.trim_matches(' ').chars() {
        if matches!(ch, '%' | '_' | '\\') {
            pattern.push('\\');
        }
        pattern.push(ch.to_ascii_lowercase());
    }
    pattern.push('%');
    pattern
}

pub(crate) async fn body(request: Request) -> Result<Value> {
    wire::no_query(request.uri())?;
    wire::json(request).await
}

fn created(
    access: &Access,
    collection: &str,
    id: i64,
    body: Option<impl serde::Serialize>,
) -> Response {
    match body {
        Some(body) => db::created(
            format!(
                "/organisations/{}/{collection}/{id}",
                access.organisation_id
            ),
            body,
        ),
        None => StatusCode::CREATED.into_response(),
    }
}

fn visible_edit(body: Option<impl serde::Serialize>) -> Response {
    body.map_or_else(
        || StatusCode::NO_CONTENT.into_response(),
        |value| axum::Json(value).into_response(),
    )
}

async fn today(conn: &mut PgConnection, state: &AppState, access: &Access) -> Result<NaiveDate> {
    Ok(
        sqlx::query_scalar("SELECT timezone(time_zone, $2)::date FROM organisations WHERE id = $1")
            .bind(access.organisation_id)
            .bind(state.business_now)
            .fetch_one(conn)
            .await?,
    )
}

async fn resolve_membership(conn: &mut PgConnection, access: &Access, id: i64) -> Result<()> {
    sqlx::query_scalar::<_, i64>(
        "SELECT id FROM memberships WHERE organisation_id = $1 AND id = $2",
    )
    .bind(access.organisation_id)
    .bind(id)
    .fetch_optional(conn)
    .await?
    .ok_or(Kind::NotFound)?;
    Ok(())
}

async fn lock_memberships(
    conn: &mut PgConnection,
    access: &Access,
    ids: impl IntoIterator<Item = Option<i64>>,
) -> Result<()> {
    let ids: Vec<i64> = ids.into_iter().flatten().collect();
    if !ids.is_empty() {
        sqlx::query(
            "SELECT id FROM memberships WHERE organisation_id = $1 AND id = ANY($2)
                     ORDER BY id FOR UPDATE",
        )
        .bind(access.organisation_id)
        .bind(ids)
        .execute(conn)
        .await?;
    }
    Ok(())
}

async fn check_eligibility(
    conn: &mut PgConnection,
    access: &Access,
    id: i64,
    permission: &str,
) -> Result<()> {
    let eligible: bool = sqlx::query_scalar(
        "SELECT EXISTS (
            SELECT 1 FROM memberships m
            JOIN role_permissions rp ON rp.organisation_id = m.organisation_id AND rp.role_id = m.role_id
            JOIN permissions p ON p.id = rp.permission_id
            WHERE m.organisation_id = $1 AND m.id = $2 AND m.state = 'active' AND p.name = $3
        )",
    ).bind(access.organisation_id).bind(id).bind(permission).fetch_one(conn).await?;
    guard(eligible, Kind::AssignmentIneligible)
}

fn guard(condition: bool, kind: Kind) -> Result<()> {
    if condition { Ok(()) } else { Err(kind.into()) }
}

fn progress(done: i64, eligible: i64) -> i64 {
    ((100 * i128::from(done))
        .checked_div(i128::from(eligible))
        .unwrap_or(0)) as i64
}

pub(crate) fn instant(value: Option<DateTime<Utc>>) -> Value {
    json!(value.map(|at| at.to_rfc3339_opts(SecondsFormat::Millis, true)))
}
