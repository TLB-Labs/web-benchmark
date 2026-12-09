use axum::{
    Json,
    extract::{Request, State},
    http::Uri,
    response::Response,
};
use serde::Serialize;
use serde_json::{Value, json};
use sqlx::{FromRow, PgConnection};

use super::{
    Query, actual_value, body, created, customers, estimated_value, guard, input, page, progress,
    read_scope, restrict_to_visible_orders, visible_project, write_scope,
};
use crate::{
    AppState,
    auth::SignedIn,
    db::{self, Change, Changes, Reference, Versioned},
    directory::Access,
    problem::{Kind, Result},
    wire::{self, Fields, Page, PageQuery},
};

#[derive(FromRow)]
struct SummaryRow {
    #[sqlx(flatten)]
    versioned: Versioned,
    name: String,
    state: String,
    customer_id: i64,
    customer_name: String,
    budget_minor: i64,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Summary<'a> {
    #[serde(flatten)]
    versioned: &'a Versioned,
    name: &'a str,
    state: &'a str,
    customer: Reference<'a>,
    #[serde(serialize_with = "db::id_as_text")]
    budget_minor: i64,
}

impl SummaryRow {
    fn render(&self) -> Summary<'_> {
        Summary {
            versioned: &self.versioned,
            name: &self.name,
            state: &self.state,
            customer: Reference {
                id: self.customer_id,
                name: &self.customer_name,
            },
            budget_minor: self.budget_minor,
        }
    }
}

#[derive(FromRow)]
pub struct Project {
    #[sqlx(flatten)]
    summary: SummaryRow,
    description: Option<String>,
    customer_state: String,
}

impl Project {
    pub fn ensure_active(&self) -> Result<()> {
        guard(
            self.summary.state == "active" && self.customer_state == "active",
            Kind::LifecycleConflict,
        )
    }

    pub(super) fn id(&self) -> i64 {
        self.summary.versioned.record.id
    }

    fn values(&self) -> Value {
        json!({
            "name": self.summary.name, "description": self.description,
            "customerId": self.summary.customer_id.to_string(), "budgetMinor": self.summary.budget_minor.to_string(),
            "state": self.summary.state,
        })
    }

    pub async fn check_budget(
        &self,
        conn: &mut PgConnection,
        access: &Access,
        extra: i64,
        approving: Option<i64>,
    ) -> Result<()> {
        let fits: bool = sqlx::query_scalar(concat!(
            "SELECT COALESCE(sum(",
            estimated_value!(),
            "), 0) + $3::bigint <= $4::bigint
             FROM work_orders w
             JOIN tasks t ON t.organisation_id = w.organisation_id AND t.work_order_id = w.id
             WHERE w.organisation_id = $1 AND w.project_id = $2 AND t.state <> 'cancelled'
              AND (w.approved_at IS NOT NULL OR w.id = $5)"
        ))
        .bind(access.organisation_id)
        .bind(self.id())
        .bind(extra)
        .bind(self.summary.budget_minor)
        .bind(approving)
        .fetch_one(conn)
        .await?;
        guard(fits, Kind::BudgetExceeded)
    }
}

const SELECT: &str = "SELECT p.*, c.name AS customer_name, c.state AS customer_state
                      FROM projects p JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id";

pub async fn find(conn: &mut PgConnection, access: &Access, id: i64) -> Result<Project> {
    let mut query = Query::new(SELECT);
    query
        .push(" WHERE p.organisation_id = ")
        .push_bind(access.organisation_id)
        .push(" AND p.id = ")
        .push_bind(id);
    visible_project(&mut query, access);
    query
        .build_query_as()
        .fetch_optional(conn)
        .await?
        .ok_or_else(|| Kind::NotFound.into())
}

pub async fn lock(conn: &mut PgConnection, access: &Access, id: i64) -> Result<Project> {
    let mut query = Query::new(SELECT);
    query
        .push(" WHERE p.organisation_id = ")
        .push_bind(access.organisation_id)
        .push(" AND p.id = ")
        .push_bind(id)
        .push(" FOR UPDATE OF p");
    query
        .build_query_as()
        .fetch_optional(conn)
        .await?
        .ok_or_else(|| Kind::NotFound.into())
}

#[derive(FromRow)]
struct Rollup {
    committed: String,
    actual: String,
    remaining: String,
    eligible: i64,
    done: i64,
    counts: Value,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Detail<'a> {
    #[serde(flatten)]
    summary: Summary<'a>,
    description: &'a Option<String>,
    committed_minor: String,
    actual_value_minor: String,
    remaining_minor: String,
    progress_percent: i64,
    work_order_counts_by_state: Value,
    work_scope: &'static str,
}

async fn detail(conn: &mut PgConnection, access: &Access, project: &Project) -> Result<Value> {
    let mut query = Query::new(
        "WITH visible_orders AS (
        SELECT w.id, w.organisation_id, w.approved_at, w.state
        FROM work_orders w WHERE w.organisation_id = ",
    );
    query
        .push_bind(access.organisation_id)
        .push(" AND w.project_id = ")
        .push_bind(project.id());
    restrict_to_visible_orders(&mut query, access);
    query.push(concat!(
        "), totals AS (
            SELECT COALESCE(sum(", estimated_value!(), ") FILTER (WHERE w.approved_at IS NOT NULL AND t.state <> 'cancelled'), 0) AS committed,
                   COALESCE(sum(", actual_value!(), ") FILTER (WHERE t.state = 'done'), 0) AS actual,
                   count(*) FILTER (WHERE w.approved_at IS NOT NULL AND t.state <> 'cancelled') AS eligible,
                   count(*) FILTER (WHERE w.approved_at IS NOT NULL AND t.state = 'done') AS done
            FROM visible_orders w JOIN tasks t ON t.organisation_id = w.organisation_id AND t.work_order_id = w.id
        )
        SELECT committed::text, actual::text, eligible, done, ("
    ));
    query.push_bind(project.summary.budget_minor).push(
        "::bigint - committed)::text AS remaining,
        (SELECT COALESCE(jsonb_object_agg(state, count), '{}'::jsonb)
         FROM (SELECT state, count(*) FROM visible_orders GROUP BY state) counts) AS counts
        FROM totals",
    );
    let mut rollup: Rollup = query.build_query_as().fetch_one(conn).await?;
    let counts = rollup.counts.as_object_mut().expect("state counts object");
    for state in input::ORDER_STATES {
        counts.entry(*state).or_insert(json!(0));
    }
    Ok(json!(Detail {
        summary: project.summary.render(),
        description: &project.description,
        committed_minor: rollup.committed,
        actual_value_minor: rollup.actual,
        remaining_minor: rollup.remaining,
        progress_percent: progress(rollup.done, rollup.eligible),
        work_order_counts_by_state: rollup.counts,
        work_scope: if access.grants("see_all_work") {
            "all"
        } else {
            "visible"
        },
    }))
}

pub async fn list(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    let (mut tx, access) = read_scope(&state, &actor, &uri).await?;
    let (params, filters) = PageQuery::with_filters(
        &uri,
        &[
            ("state", input::archive_filter),
            ("customerId", input::query_id),
        ],
    )?;
    let customer_id = filters
        .get("customerId")
        .and_then(|value| wire::positive_id(value));
    let result: Page<SummaryRow> = page(
        &mut tx, &params,
        "SELECT p.id, p.created_at, p.updated_at, p.version, p.name, p.state, p.customer_id, p.budget_minor, c.name AS customer_name ",
        |query| {
            query.push("FROM projects p JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
                        WHERE p.organisation_id = ").push_bind(access.organisation_id);
            visible_project(query, &access);
            let state = params.state.as_deref().unwrap_or("active");
            if state != "all" { query.push(" AND p.state = ").push_bind(state); }
            if let Some(id) = customer_id { query.push(" AND p.customer_id = ").push_bind(id); }
        },
        r#" ORDER BY p.created_at DESC, p.id::text COLLATE "C""#,
    ).await?;
    tx.commit().await?;
    Ok(Json(result.map(|row| json!(row.render()))))
}

pub async fn get(State(state): State<AppState>, actor: SignedIn, uri: Uri) -> Result<Json<Value>> {
    let (mut tx, access) = read_scope(&state, &actor, &uri).await?;
    let project = find(&mut tx, &access, wire::path_id(&uri, 4, "projectId")?).await?;
    wire::no_query(&uri)?;
    let result = detail(&mut tx, &access, &project).await?;
    tx.commit().await?;
    Ok(Json(result))
}

fn budget(value: Value) -> wire::Check<i64> {
    input::minor(value, 1_000_000_000_000)
}

pub async fn create(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let (mut tx, access) = write_scope(&state, &actor, request.uri()).await?;
    access.require("manage_projects")?;
    let mut fields = Fields::new(body(request).await?)?;
    let customer_id = fields.required("customerId", wire::record_id);
    let name = fields.required("name", input::name);
    let budget = fields.required("budgetMinor", budget);
    let description = fields
        .optional("description", wire::nullable(input::description))
        .flatten();
    fields.finish()?;
    let customer_id = customer_id.expect("validated customer");
    let customer = customers::lock_shared(&mut tx, &access, customer_id).await?;
    guard(customer.state() == "active", Kind::LifecycleConflict)?;

    let activity = access.activity();
    let project_id: i64 = sqlx::query_scalar(
        "INSERT INTO projects (organisation_id, customer_id, name, budget_minor, description, created_at, updated_at)
         VALUES ($1, $2, $3, $4, $5, $6, $6) RETURNING id",
    ).bind(access.organisation_id).bind(customer_id).bind(name.expect("validated name"))
        .bind(budget.expect("validated budget")).bind(description).bind(activity.at).fetch_one(&mut *tx).await?;
    let project = lock(&mut tx, &access, project_id).await?;
    activity
        .record(
            &mut tx,
            "project",
            project_id,
            Change::Created(project.values()),
        )
        .await?;
    let result = if access.grants("see_all_work") {
        Some(detail(&mut tx, &access, &project).await?)
    } else {
        None
    };
    tx.commit().await?;
    Ok(created(&access, "projects", project_id, result))
}

pub async fn update(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Json<Value>> {
    let (mut tx, access) = write_scope(&state, &actor, request.uri()).await?;
    let id = wire::path_id(request.uri(), 4, "projectId")?;
    find(&mut tx, &access, id).await?;
    access.require("manage_projects")?;

    let mut fields = Fields::new(body(request).await?)?;
    let version = fields.required("version", wire::version);
    let next_state = fields.optional("state", |value| wire::choice(value, input::ARCHIVE_STATES));
    let name = fields.optional("name", input::name);
    let budget = fields.optional("budgetMinor", budget);
    let description = fields.optional("description", wire::nullable(input::description));
    fields.finish()?;
    input::combination(
        next_state.is_some() != (name.is_some() || budget.is_some() || description.is_some()),
    )?;

    let mut project = lock(&mut tx, &access, id).await?;
    project
        .summary
        .versioned
        .check(version.expect("validated version"))?;
    if next_state.as_deref() != Some(project.summary.state.as_str()) {
        let restoring = next_state.as_deref() == Some("active");
        if restoring {
            project.customer_state = sqlx::query_scalar(
                "SELECT state FROM customers WHERE organisation_id = $1 AND id = $2 FOR SHARE",
            )
            .bind(access.organisation_id)
            .bind(project.summary.customer_id)
            .fetch_one(&mut *tx)
            .await?;
        }
        guard(
            project.customer_state == "active" && (project.summary.state == "active" || restoring),
            Kind::LifecycleConflict,
        )?;
        if next_state.as_deref() == Some("archived") {
            let has_open_orders: bool = sqlx::query_scalar(
                "SELECT EXISTS (SELECT 1 FROM work_orders WHERE organisation_id = $1 AND project_id = $2
                                AND state NOT IN ('closed', 'cancelled'))",
            ).bind(access.organisation_id).bind(id).fetch_one(&mut *tx).await?;
            guard(!has_open_orders, Kind::LifecycleConflict)?;
        }

        let before = project.values();
        if let Some(name) = name {
            project.summary.name = name;
        }
        if let Some(description) = description {
            project.description = description;
        }
        if let Some(budget) = budget {
            let reduced = budget < project.summary.budget_minor;
            project.summary.budget_minor = budget;
            if reduced {
                project.check_budget(&mut tx, &access, 0, None).await?;
            }
        }
        let action = match next_state.as_deref() {
            Some("archived") => "archived",
            Some("active") => "restored",
            _ => "updated",
        };
        if let Some(state) = next_state {
            project.summary.state = state;
        }
        if let Some(change) = Changes::between(before, project.values()).into_change(action) {
            let activity = access.activity();
            project.summary.versioned = sqlx::query_as(
                "UPDATE projects SET name = $3, description = $4, budget_minor = $5, state = $6,
                 version = version + 1, updated_at = $7 WHERE organisation_id = $1 AND id = $2
                 RETURNING id, created_at, updated_at, version",
            )
            .bind(access.organisation_id)
            .bind(id)
            .bind(&project.summary.name)
            .bind(&project.description)
            .bind(project.summary.budget_minor)
            .bind(&project.summary.state)
            .bind(activity.at)
            .fetch_one(&mut *tx)
            .await?;
            activity.record(&mut tx, "project", id, change).await?;
        }
    }
    let result = detail(&mut tx, &access, &project).await?;
    tx.commit().await?;
    Ok(Json(result))
}
