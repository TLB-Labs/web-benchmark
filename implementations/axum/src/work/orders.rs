use axum::{
    Json,
    extract::{Request, State},
    http::Uri,
    response::Response,
};
use chrono::{DateTime, NaiveDate, Utc};
use serde::Serialize;
use serde_json::{Value, json};
use sqlx::{FromRow, PgConnection};

use super::{
    Query, actual_value, body, check_eligibility, created, estimated_value, guard, input, instant,
    lock_memberships, page, progress, projects, read_scope, resolve_membership,
    restrict_to_visible_orders, search_pattern, tasks, today, visible_edit, visible_order,
    write_scope,
};
use crate::{
    AppState,
    auth::SignedIn,
    db::{Activity, Change, Changes, Reference, Versioned, WorkAncestry},
    directory::Access,
    notifications::{self, Batch, EventType},
    problem::{Kind, Result},
    wire::{self, Fields, Page, PageQuery},
};

const OPEN_STATES: &[&str] = &["draft", "approved", "in_progress"];
const ACTIONS: &[&str] = &[
    "approve",
    "complete",
    "sign_off",
    "refuse_sign_off",
    "cancel",
];

#[derive(FromRow)]
struct SummaryRow {
    #[sqlx(flatten)]
    versioned: Versioned,
    number: i64,
    title: String,
    state: String,
    priority: String,
    due_date: Option<NaiveDate>,
    owner_membership_id: i64,
    project_id: i64,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Summary<'a> {
    #[serde(flatten)]
    versioned: &'a Versioned,
    number: i64,
    title: &'a str,
    state: &'a str,
    priority: &'a str,
    due_date: Option<NaiveDate>,
    overdue: bool,
    owner: Reference<'a>,
}

impl SummaryRow {
    fn render<'a>(&'a self, today: NaiveDate, owner_name: &'a str) -> Summary<'a> {
        Summary {
            versioned: &self.versioned,
            number: self.number,
            title: &self.title,
            state: &self.state,
            priority: &self.priority,
            due_date: self.due_date,
            overdue: OPEN_STATES.contains(&self.state.as_str())
                && self.due_date.is_some_and(|due| due < today),
            owner: Reference {
                id: self.owner_membership_id,
                name: owner_name,
            },
        }
    }
}

#[derive(FromRow)]
pub struct Order {
    #[sqlx(flatten)]
    summary: SummaryRow,
    description: Option<String>,
    last_reason: Option<String>,
    pub approved_at: Option<DateTime<Utc>>,
    closed_at: Option<DateTime<Utc>>,
}

impl Order {
    pub fn id(&self) -> i64 {
        self.summary.versioned.record.id
    }
    pub fn state(&self) -> &str {
        &self.summary.state
    }
    pub fn project_id(&self) -> i64 {
        self.summary.project_id
    }

    pub fn owner_id(&self) -> i64 {
        self.summary.owner_membership_id
    }
    pub fn number(&self) -> i64 {
        self.summary.number
    }
    pub fn title(&self) -> &str {
        &self.summary.title
    }

    pub fn can_manage(&self, access: &Access) -> bool {
        self.summary.owner_membership_id == access.id || access.grants("manage_work_orders")
    }

    pub fn require_manage(&self, access: &Access) -> Result<()> {
        guard(self.can_manage(access), Kind::Forbidden)
    }

    pub fn ensure_open(&self) -> Result<()> {
        guard(OPEN_STATES.contains(&self.state()), Kind::LifecycleConflict)
    }

    fn ancestry(&self) -> WorkAncestry {
        WorkAncestry {
            parent_type: "project",
            parent_id: self.project_id(),
            work_order_id: Some(self.id()),
        }
    }

    fn values(&self) -> Value {
        json!({
            "number": self.summary.number, "projectId": self.project_id().to_string(),
            "title": self.summary.title, "description": self.description, "priority": self.summary.priority,
            "dueDate": self.summary.due_date, "ownerId": self.summary.owner_membership_id.to_string(),
            "state": self.state(), "lastReason": self.last_reason, "closedAt": instant(self.closed_at),
        })
    }

    async fn save(
        &mut self,
        conn: &mut PgConnection,
        activity: &Activity,
        before: Value,
        action: &'static str,
    ) -> Result<()> {
        if let Some(change) = Changes::between(before, self.values()).into_change(action) {
            self.summary.versioned = sqlx::query_as(
                "UPDATE work_orders SET title = $3, owner_membership_id = $4, priority = $5,
                 due_date = $6, description = $7, state = $8, last_reason = $9, approved_at = $10,
                 closed_at = $11, version = version + 1, updated_at = $12
                 WHERE organisation_id = $1 AND id = $2 RETURNING id, created_at, updated_at, version",
            ).bind(activity.organisation_id).bind(self.id()).bind(&self.summary.title)
                .bind(self.summary.owner_membership_id).bind(&self.summary.priority).bind(self.summary.due_date)
                .bind(&self.description).bind(self.state()).bind(&self.last_reason).bind(self.approved_at)
                .bind(self.closed_at).bind(activity.at).fetch_one(&mut *conn).await?;
            activity
                .record_work(conn, "work_order", self.id(), change, self.ancestry())
                .await?;
        }
        Ok(())
    }

    pub async fn advance_for_task(
        &mut self,
        conn: &mut PgConnection,
        activity: &Activity,
        started: bool,
    ) -> Result<()> {
        if started && self.state() == "approved" {
            let before = self.values();
            self.summary.state = "in_progress".to_owned();
            return self.save(conn, activity, before, "started").await;
        }
        sqlx::query("UPDATE work_orders SET version = version + 1, updated_at = $3 WHERE organisation_id = $1 AND id = $2")
            .bind(activity.organisation_id).bind(self.id()).bind(activity.at).execute(conn).await?;
        Ok(())
    }
}

async fn find_visible(
    conn: &mut PgConnection,
    access: &Access,
    id: i64,
    lock: bool,
) -> Result<Option<Order>> {
    let mut query = Query::new("SELECT w.* FROM work_orders w WHERE w.organisation_id = ");
    query
        .push_bind(access.organisation_id)
        .push(" AND w.id = ")
        .push_bind(id);
    visible_order(&mut query, access);
    if lock {
        query.push(" FOR NO KEY UPDATE OF w");
    }
    Ok(query.build_query_as().fetch_optional(conn).await?)
}

pub async fn find(conn: &mut PgConnection, access: &Access, id: i64) -> Result<Order> {
    find_visible(conn, access, id, false)
        .await?
        .ok_or_else(|| Kind::NotFound.into())
}

pub(super) async fn lock(conn: &mut PgConnection, access: &Access, id: i64) -> Result<Order> {
    let order = find_visible(conn, access, id, true)
        .await?
        .ok_or(Kind::NotFound)?;
    // An assignment used for visibility may have changed while waiting for the row.
    guard(remains_visible(conn, access, id).await?, Kind::NotFound)?;
    Ok(order)
}

pub async fn remains_visible(conn: &mut PgConnection, access: &Access, id: i64) -> Result<bool> {
    if access.grants("see_all_work") {
        return Ok(true);
    }
    Ok(find_visible(conn, access, id, false).await?.is_some())
}

#[derive(FromRow)]
struct Rollup {
    estimated: String,
    actual: String,
    eligible: i64,
    done: i64,
}

async fn rollup(conn: &mut PgConnection, access: &Access, id: i64) -> Result<Rollup> {
    Ok(sqlx::query_as(concat!(
        "SELECT COALESCE(sum(", estimated_value!(), ") FILTER (WHERE t.state <> 'cancelled'), 0)::text AS estimated,
                COALESCE(sum(", actual_value!(), ") FILTER (WHERE t.state = 'done'), 0)::text AS actual,
                count(*) FILTER (WHERE t.state <> 'cancelled') AS eligible, count(*) FILTER (WHERE t.state = 'done') AS done
         FROM tasks t WHERE t.organisation_id = $1 AND t.work_order_id = $2"
    )).bind(access.organisation_id).bind(id).fetch_one(conn).await?)
}

#[derive(FromRow)]
struct References {
    project_name: String,
    customer_id: i64,
    customer_name: String,
    owner_name: String,
}

#[derive(Serialize)]
struct ProjectReference<'a> {
    #[serde(flatten)]
    project: Reference<'a>,
    customer: Reference<'a>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Detail<'a> {
    #[serde(flatten)]
    summary: Summary<'a>,
    project: ProjectReference<'a>,
    description: &'a Option<String>,
    last_reason: &'a Option<String>,
    closed_at: Value,
    estimated_value_minor: String,
    actual_value_minor: String,
    progress_percent: i64,
    task_preview: Vec<Value>,
}

async fn detail(
    conn: &mut PgConnection,
    state: &AppState,
    access: &Access,
    order: &Order,
) -> Result<Value> {
    let today = today(conn, state, access).await?;
    let refs: References = sqlx::query_as(
        "SELECT p.name AS project_name, c.id AS customer_id, c.name AS customer_name, u.name AS owner_name
         FROM projects p JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
         JOIN memberships m ON m.organisation_id = p.organisation_id AND m.id = $3
         JOIN users u ON u.id = m.user_id
         WHERE p.organisation_id = $1 AND p.id = $2",
    ).bind(access.organisation_id).bind(order.project_id()).bind(order.summary.owner_membership_id)
        .fetch_one(&mut *conn).await?;
    let rollup = rollup(conn, access, order.id()).await?;
    let preview = tasks::preview(conn, access, order.id()).await?;
    Ok(json!(Detail {
        summary: order.summary.render(today, &refs.owner_name),
        project: ProjectReference {
            project: Reference {
                id: order.project_id(),
                name: &refs.project_name
            },
            customer: Reference {
                id: refs.customer_id,
                name: &refs.customer_name
            },
        },
        description: &order.description,
        last_reason: &order.last_reason,
        closed_at: instant(order.closed_at),
        estimated_value_minor: rollup.estimated,
        actual_value_minor: rollup.actual,
        progress_percent: progress(rollup.done, rollup.eligible),
        task_preview: preview,
    }))
}

#[derive(FromRow)]
struct ListRow {
    #[sqlx(flatten)]
    summary: SummaryRow,
    owner_name: String,
    project_name: String,
}

#[derive(Serialize)]
struct ListItem<'a> {
    #[serde(flatten)]
    summary: Summary<'a>,
    project: Reference<'a>,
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
            ("q", input::query_search),
            ("projectId", input::query_id),
            ("state", |value| {
                input::query_choice(value, input::ORDER_STATES)
            }),
            ("priority", |value| {
                input::query_choice(value, input::PRIORITIES)
            }),
            ("ownerId", input::query_id),
            ("assigneeId", input::query_id),
            ("overdue", input::query_bool),
            ("includeArchived", input::query_bool),
        ],
    )?;
    let today = today(&mut tx, &state, &access).await?;
    let search = filters
        .get("q")
        .map(|q| (search_pattern(q), wire::positive_id(q.trim_matches(' '))));
    let include_archived = filters
        .get("includeArchived")
        .is_some_and(|value| value == "true");
    let filter_id = |key| filters.get(key).and_then(|value| wire::positive_id(value));
    let result: Page<ListRow> = page(
        &mut tx,
        &params,
        "SELECT w.id, w.version, w.created_at, w.updated_at, w.number, w.title, w.state, w.priority,
                w.due_date, w.owner_membership_id, w.project_id, p.name AS project_name, u.name AS owner_name ",
        |query| {
            query.push("FROM work_orders w
                JOIN projects p ON p.organisation_id = w.organisation_id AND p.id = w.project_id
                JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
                JOIN memberships m ON m.organisation_id = w.organisation_id AND m.id = w.owner_membership_id
                JOIN users u ON u.id = m.user_id
                WHERE w.organisation_id = ").push_bind(access.organisation_id);
            restrict_to_visible_orders(query, &access);
            if !include_archived { query.push(" AND p.state = 'active' AND c.state = 'active'"); }
            if let Some(id) = filter_id("projectId") { query.push(" AND w.project_id = ").push_bind(id); }
            if let Some(id) = filter_id("ownerId") { query.push(" AND w.owner_membership_id = ").push_bind(id); }
            if let Some(id) = filter_id("assigneeId") {
                query.push(" AND EXISTS (SELECT 1 FROM tasks t
                             WHERE t.organisation_id = w.organisation_id AND t.work_order_id = w.id
                               AND t.assignee_membership_id = ").push_bind(id).push(")");
            }
            if let Some(state) = &params.state { query.push(" AND w.state = ").push_bind(state.as_str()); }
            if let Some(priority) = filters.get("priority") { query.push(" AND w.priority = ").push_bind(priority.as_str()); }
            if let Some(overdue) = filters.get("overdue") {
                query.push(" AND (w.state IN ('draft', 'approved', 'in_progress')
                                  AND w.due_date IS NOT NULL AND w.due_date < ").push_bind(today)
                    .push(") = ").push_bind(overdue == "true");
            }
            if let Some((pattern, number)) = &search {
                query.push(r#" AND (translate(w.title, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') COLLATE "C" LIKE "#)
                    .push_bind(pattern.as_str());
                if let Some(number) = number { query.push(" OR w.number = ").push_bind(*number); }
                query.push(")");
            }
        },
        " ORDER BY w.number DESC",
    ).await?;
    tx.commit().await?;
    Ok(Json(result.map(|row| {
        json!(ListItem {
            summary: row.summary.render(today, &row.owner_name),
            project: Reference {
                id: row.summary.project_id,
                name: &row.project_name
            },
        })
    })))
}

pub async fn get(State(state): State<AppState>, actor: SignedIn, uri: Uri) -> Result<Json<Value>> {
    let (mut tx, access) = read_scope(&state, &actor, &uri).await?;
    let order = find(&mut tx, &access, wire::path_id(&uri, 4, "workOrderId")?).await?;
    wire::no_query(&uri)?;
    let result = detail(&mut tx, &state, &access, &order).await?;
    tx.commit().await?;
    Ok(Json(result))
}

struct Input {
    title: Option<String>,
    owner_id: Option<i64>,
    priority: Option<String>,
    due_date: Option<Option<NaiveDate>>,
    description: Option<Option<String>>,
}

impl Input {
    fn read(fields: &mut Fields, create: bool) -> Self {
        Self {
            title: fields.read(create, "title", input::name),
            owner_id: fields.read(create, "ownerId", wire::record_id),
            priority: fields.optional("priority", |value| wire::choice(value, input::PRIORITIES)),
            due_date: fields.optional("dueDate", wire::nullable(input::date)),
            description: fields.optional("description", wire::nullable(input::description)),
        }
    }

    fn has_changes(&self) -> bool {
        self.title.is_some()
            || self.owner_id.is_some()
            || self.priority.is_some()
            || self.due_date.is_some()
            || self.description.is_some()
    }

    fn apply(self, order: &mut Order) {
        if let Some(value) = self.title {
            order.summary.title = value;
        }
        if let Some(value) = self.owner_id {
            order.summary.owner_membership_id = value;
        }
        if let Some(value) = self.priority {
            order.summary.priority = value;
        }
        if let Some(value) = self.due_date {
            order.summary.due_date = value;
        }
        if let Some(value) = self.description {
            order.description = value;
        }
    }
}

pub async fn create(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let (mut tx, access) = write_scope(&state, &actor, request.uri()).await?;
    access.require("manage_work_orders")?;
    let mut fields = Fields::new(body(request).await?)?;
    let project_id = fields.required("projectId", wire::record_id);
    let input = Input::read(&mut fields, true);
    fields.finish()?;
    let project_id = project_id.expect("validated project");
    let owner = input.owner_id.expect("validated owner");
    projects::find(&mut tx, &access, project_id).await?;
    resolve_membership(&mut tx, &access, owner).await?;
    projects::lock(&mut tx, &access, project_id)
        .await?
        .ensure_active()?;
    lock_memberships(&mut tx, &access, [Some(owner)]).await?;
    check_eligibility(&mut tx, &access, owner, "own_work_orders").await?;

    let activity = access.activity();
    let number: i64 = sqlx::query_scalar(
        "UPDATE work_order_counters SET last_number = last_number + 1, updated_at = $2
         WHERE organisation_id = $1 RETURNING last_number",
    )
    .bind(access.organisation_id)
    .bind(activity.at)
    .fetch_one(&mut *tx)
    .await?;
    let order: Order = sqlx::query_as(
        "INSERT INTO work_orders (organisation_id, project_id, owner_membership_id, number, title,
                                  description, priority, due_date, created_at, updated_at)
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $9) RETURNING *",
    )
    .bind(access.organisation_id)
    .bind(project_id)
    .bind(owner)
    .bind(number)
    .bind(input.title.expect("validated title"))
    .bind(input.description.flatten())
    .bind(input.priority.as_deref().unwrap_or("normal"))
    .bind(input.due_date.flatten())
    .bind(activity.at)
    .fetch_one(&mut *tx)
    .await?;
    activity
        .record_work(
            &mut tx,
            "work_order",
            order.id(),
            Change::Created(order.values()),
            order.ancestry(),
        )
        .await?;
    let result = if access.grants("see_all_work") || owner == access.id {
        Some(detail(&mut tx, &state, &access, &order).await?)
    } else {
        None
    };
    tx.commit().await?;
    Ok(created(&access, "work-orders", order.id(), result))
}

pub async fn update(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let (mut tx, access) = write_scope(&state, &actor, request.uri()).await?;
    let mut order = lock(
        &mut tx,
        &access,
        wire::path_id(request.uri(), 4, "workOrderId")?,
    )
    .await?;
    order.require_manage(&access)?;
    let mut fields = Fields::new(body(request).await?)?;
    let version = fields.required("version", wire::version);
    let input = Input::read(&mut fields, false);
    fields.finish()?;
    input::combination(input.has_changes())?;
    if let Some(owner) = input.owner_id {
        resolve_membership(&mut tx, &access, owner).await?;
    }
    order
        .summary
        .versioned
        .check(version.expect("validated version"))?;
    projects::lock(&mut tx, &access, order.project_id())
        .await?
        .ensure_active()?;
    order.ensure_open()?;

    let before = order.values();
    let previous_owner = order.summary.owner_membership_id;
    input.apply(&mut order);
    let owner = order.summary.owner_membership_id;
    if owner != previous_owner {
        lock_memberships(&mut tx, &access, [Some(previous_owner), Some(owner)]).await?;
        check_eligibility(&mut tx, &access, owner, "own_work_orders").await?;
    }
    let activity = access.activity();
    order.save(&mut tx, &activity, before, "updated").await?;
    let result = if remains_visible(&mut tx, &access, order.id()).await? {
        Some(detail(&mut tx, &state, &access, &order).await?)
    } else {
        None
    };
    if owner != previous_owner {
        let mut batch = Batch::default();
        batch.add(
            EventType::WorkOrderOwnerChanged,
            order.id(),
            &order,
            None,
            [Some(owner)],
        );
        batch.enqueue(&mut tx, &activity).await?;
    }
    tx.commit().await?;
    Ok(visible_edit(result))
}

pub async fn transition(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Json<Value>> {
    let (mut tx, access) = write_scope(&state, &actor, request.uri()).await?;
    let mut order = lock(
        &mut tx,
        &access,
        wire::path_id(request.uri(), 4, "workOrderId")?,
    )
    .await?;
    let value = wire::transition_json(request, |action| match action {
        "approve" => access.require("approve_work_orders"),
        "complete" => order.require_manage(&access),
        "sign_off" | "refuse_sign_off" => access.require("sign_off_work_orders"),
        "cancel" => access.require("manage_work_orders"),
        _ => Ok(()),
    })
    .await?;
    let mut fields = Fields::new(value)?;
    let version = fields.required("version", wire::version);
    let action = fields.required("action", |value| wire::choice(value, ACTIONS));
    let reason = match action.as_deref() {
        Some("refuse_sign_off" | "cancel") => fields.required("reason", input::reason),
        _ => None,
    };
    let ids = if action.as_deref() == Some("refuse_sign_off") {
        fields.record_ids("taskIds")
    } else {
        None
    };
    fields.finish()?;

    let mut selected = match ids {
        Some(ids) => tasks::visible_selected(&mut tx, &access, &ids).await?,
        None => Vec::new(),
    };
    order
        .summary
        .versioned
        .check(version.expect("validated version"))?;
    let project = projects::lock(&mut tx, &access, order.project_id()).await?;
    project.ensure_active()?;
    let activity = access.activity();
    let before = order.values();

    let mut batch = Batch::default();
    let owner = Some(order.owner_id());
    let action = match action.as_deref().expect("validated action") {
        "approve" => {
            guard(order.state() == "draft", Kind::LifecycleConflict)?;
            let values = rollup(&mut tx, &access, order.id()).await?;
            guard(values.estimated != "0", Kind::LifecycleConflict)?;
            project
                .check_budget(&mut tx, &access, 0, Some(order.id()))
                .await?;
            order.approved_at.get_or_insert(activity.at);
            order.summary.state = "approved".to_owned();
            batch.add(
                EventType::WorkOrderApproved,
                order.id(),
                &order,
                None,
                [owner],
            );
            "approved"
        }
        "complete" => {
            guard(order.state() == "in_progress", Kind::LifecycleConflict)?;
            let values = rollup(&mut tx, &access, order.id()).await?;
            guard(
                values.done > 0 && values.done == values.eligible,
                Kind::LifecycleConflict,
            )?;
            order.summary.state = "completed".to_owned();
            batch.add(
                EventType::WorkOrderCompleted,
                order.id(),
                &order,
                None,
                notifications::sign_off_members(&mut tx, &access).await?,
            );
            "completed"
        }
        "sign_off" => {
            guard(order.state() == "completed", Kind::LifecycleConflict)?;
            order.closed_at = Some(activity.at);
            order.summary.state = "closed".to_owned();
            batch.add(
                EventType::WorkOrderSignedOff,
                order.id(),
                &order,
                None,
                [owner],
            );
            "signed_off"
        }
        "refuse_sign_off" => {
            guard(
                order.state() == "completed"
                    && selected
                        .iter()
                        .all(|task| task.work_order_id == order.id() && task.state == "done"),
                Kind::LifecycleConflict,
            )?;
            let reason = reason.expect("validated reason");
            lock_memberships(
                &mut tx,
                &access,
                selected.iter().map(tasks::Task::assignee_id),
            )
            .await?;
            for task in &mut selected {
                task.reopen(&mut tx, &activity, &reason).await?;
                batch.add(
                    EventType::TaskReopened,
                    task.id(),
                    &order,
                    Some(task),
                    [task.assignee_id()],
                );
            }
            order.last_reason = Some(reason);
            order.summary.state = "in_progress".to_owned();
            batch.add(
                EventType::WorkOrderSignOffRefused,
                order.id(),
                &order,
                None,
                [owner],
            );
            "refused_sign_off"
        }
        "cancel" => {
            order.ensure_open()?;
            let reason = reason.expect("validated reason");
            let mut unfinished = tasks::unfinished(&mut tx, &access, order.id()).await?;
            lock_memberships(
                &mut tx,
                &access,
                unfinished.iter().map(tasks::Task::assignee_id),
            )
            .await?;
            batch.add(
                EventType::WorkOrderCancelled,
                order.id(),
                &order,
                None,
                std::iter::once(owner).chain(unfinished.iter().map(tasks::Task::assignee_id)),
            );
            for task in &mut unfinished {
                task.cancel(&mut tx, &activity, &reason).await?;
            }
            order.last_reason = Some(reason);
            order.summary.state = "cancelled".to_owned();
            "cancelled"
        }
        _ => unreachable!("validated action"),
    };
    order.save(&mut tx, &activity, before, action).await?;
    let result = detail(&mut tx, &state, &access, &order).await?;
    batch.enqueue(&mut tx, &activity).await?;
    tx.commit().await?;
    Ok(Json(result))
}
