use axum::{
    Json,
    extract::{Request, State},
    http::{StatusCode, Uri},
    response::Response,
};
use chrono::{DateTime, Utc};
use serde::Serialize;
use serde_json::{Value, json};
use sqlx::{FromRow, PgConnection};

use super::{
    Query, body, check_eligibility, created, guard, input, instant, lock_memberships,
    orders::{self, Order},
    page, projects, read_scope, resolve_membership, visible_edit, visible_order, write_scope,
};
use crate::{
    AppState,
    auth::SignedIn,
    db::{self, Activity, Change, Changes, Reference, Versioned, WorkAncestry},
    directory::Access,
    jobs::{self, Job},
    notifications::{Batch, EventType},
    problem::{Kind, Result},
    wire::{self, Fields, Page, PageQuery},
};

const ACTIONS: &[&str] = &["start", "block", "unblock", "finish", "cancel"];
const UNFINISHED: &[&str] = &["to_do", "in_progress", "blocked"];
const TASK_ORDER: &str = r#" ORDER BY t.position, t.id::text COLLATE "C""#;
const ASSIGNEE_JOIN: &str = " LEFT JOIN memberships m ON m.organisation_id = t.organisation_id AND m.id = t.assignee_membership_id
                             LEFT JOIN users u ON u.id = m.user_id ";

#[derive(Clone, Copy, Default, FromRow, PartialEq)]
struct Assignment {
    assignee_membership_id: Option<i64>,
    scheduled_start: Option<DateTime<Utc>>,
    scheduled_end: Option<DateTime<Utc>>,
}

impl Assignment {
    async fn guard_overlap(
        &self,
        conn: &mut PgConnection,
        access: &Access,
        task_id: Option<i64>,
    ) -> Result<()> {
        if let (Some(start), Some(end)) = (self.scheduled_start, self.scheduled_end) {
            let overlap: bool = sqlx::query_scalar(
                "SELECT EXISTS (SELECT 1 FROM tasks
                                WHERE organisation_id = $1 AND assignee_membership_id = $2
                                  AND state IN ('to_do', 'in_progress', 'blocked')
                                  AND scheduled_start < $3 AND scheduled_end > $4
                                  AND id IS DISTINCT FROM $5)",
            )
            .bind(access.organisation_id)
            .bind(self.assignee_membership_id)
            .bind(end)
            .bind(start)
            .bind(task_id)
            .fetch_one(conn)
            .await?;
            guard(!overlap, Kind::ScheduleOverlap)?;
        }
        Ok(())
    }
}

#[derive(Clone, FromRow)]
pub struct Task {
    #[sqlx(flatten)]
    versioned: Versioned,
    pub work_order_id: i64,
    title: String,
    description: Option<String>,
    position: i32,
    estimated_minutes: i32,
    actual_minutes: Option<i32>,
    hourly_rate_minor: i64,
    #[sqlx(flatten)]
    assignment: Assignment,
    last_reason: Option<String>,
    pub state: String,
}

fn value(minutes: i32, hourly_rate_minor: i64) -> i64 {
    (i64::from(minutes) * hourly_rate_minor + 30) / 60
}

#[derive(PartialEq, Serialize)]
struct ActivityInstant(#[serde(serialize_with = "db::instant")] DateTime<Utc>);

impl Task {
    pub(super) fn id(&self) -> i64 {
        self.versioned.record.id
    }

    pub fn title(&self) -> &str {
        &self.title
    }

    pub fn assignee_id(&self) -> Option<i64> {
        self.assignment.assignee_membership_id
    }

    fn values(&self) -> Value {
        json!({
            "workOrderId": self.work_order_id.to_string(), "title": self.title, "description": self.description,
            "position": self.position, "estimatedMinutes": self.estimated_minutes,
            "hourlyRateMinor": self.hourly_rate_minor.to_string(), "actualMinutes": self.actual_minutes,
            "assigneeId": self.assignee_id().map(|id| id.to_string()),
            "scheduledStart": instant(self.assignment.scheduled_start), "scheduledEnd": instant(self.assignment.scheduled_end),
            "lastReason": self.last_reason, "state": self.state,
        })
    }

    fn detail(&self, assignee_name: Option<&str>) -> Value {
        json!(Detail {
            versioned: &self.versioned,
            work_order_id: self.work_order_id,
            title: &self.title,
            description: &self.description,
            position: self.position,
            estimated_minutes: self.estimated_minutes,
            actual_minutes: self.actual_minutes,
            hourly_rate_minor: self.hourly_rate_minor,
            state: &self.state,
            assignee: assignee_ref(self.assignee_id(), assignee_name),
            scheduled_start: instant(self.assignment.scheduled_start),
            scheduled_end: instant(self.assignment.scheduled_end),
            last_reason: &self.last_reason,
            estimated_value_minor: value(self.estimated_minutes, self.hourly_rate_minor),
            actual_value_minor: self.actual_minutes.map(|minutes| value(
                minutes,
                self.hourly_rate_minor
            )
            .to_string()),
        })
    }

    fn ancestry(&self) -> WorkAncestry {
        WorkAncestry {
            parent_type: "work_order",
            parent_id: self.work_order_id,
            work_order_id: Some(self.work_order_id),
        }
    }

    async fn save(
        &mut self,
        conn: &mut PgConnection,
        activity: &Activity,
        before: &Self,
        action: &'static str,
    ) -> Result<bool> {
        let mut changes = Changes::between(before.values(), self.values());
        // Compare stored instants at their full precision while emitting milliseconds.
        changes.field(
            "scheduledStart",
            before.assignment.scheduled_start.map(ActivityInstant),
            self.assignment.scheduled_start.map(ActivityInstant),
        );
        changes.field(
            "scheduledEnd",
            before.assignment.scheduled_end.map(ActivityInstant),
            self.assignment.scheduled_end.map(ActivityInstant),
        );
        if let Some(change) = changes.into_change(action) {
            self.versioned = sqlx::query_as(
                "UPDATE tasks SET title = $3, description = $4, position = $5, estimated_minutes = $6,
                 hourly_rate_minor = $7, actual_minutes = $8, assignee_membership_id = $9,
                 scheduled_start = $10, scheduled_end = $11, state = $12, last_reason = $13,
                 version = version + 1, updated_at = $14 WHERE organisation_id = $1 AND id = $2
                 RETURNING id, created_at, updated_at, version",
            ).bind(activity.organisation_id).bind(self.id()).bind(&self.title).bind(&self.description)
                .bind(self.position).bind(self.estimated_minutes).bind(self.hourly_rate_minor).bind(self.actual_minutes)
                .bind(self.assignee_id()).bind(self.assignment.scheduled_start).bind(self.assignment.scheduled_end)
                .bind(&self.state).bind(&self.last_reason).bind(activity.at).fetch_one(&mut *conn).await?;
            activity
                .record_work(conn, "task", self.id(), change, self.ancestry())
                .await?;
            return Ok(true);
        }
        Ok(false)
    }

    pub async fn reopen(
        &mut self,
        conn: &mut PgConnection,
        activity: &Activity,
        reason: &str,
    ) -> Result<()> {
        let before = self.clone();
        self.state = "in_progress".to_owned();
        self.assignment.scheduled_start = None;
        self.assignment.scheduled_end = None;
        self.actual_minutes = None;
        self.last_reason = Some(reason.to_owned());
        self.save(conn, activity, &before, "reopened").await?;
        Ok(())
    }

    pub async fn cancel(
        &mut self,
        conn: &mut PgConnection,
        activity: &Activity,
        reason: &str,
    ) -> Result<()> {
        let before = self.clone();
        self.state = "cancelled".to_owned();
        self.last_reason = Some(reason.to_owned());
        self.save(conn, activity, &before, "cancelled").await?;
        Ok(())
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Detail<'a> {
    #[serde(flatten)]
    versioned: &'a Versioned,
    #[serde(serialize_with = "db::id_as_text")]
    work_order_id: i64,
    title: &'a str,
    description: &'a Option<String>,
    position: i32,
    estimated_minutes: i32,
    actual_minutes: Option<i32>,
    #[serde(serialize_with = "db::id_as_text")]
    hourly_rate_minor: i64,
    state: &'a str,
    assignee: Option<Reference<'a>>,
    scheduled_start: Value,
    scheduled_end: Value,
    last_reason: &'a Option<String>,
    #[serde(serialize_with = "db::id_as_text")]
    estimated_value_minor: i64,
    actual_value_minor: Option<String>,
}

fn assignee_ref(id: Option<i64>, name: Option<&str>) -> Option<Reference<'_>> {
    id.zip(name).map(|(id, name)| Reference { id, name })
}

#[derive(FromRow)]
pub(super) struct NamedTask {
    #[sqlx(flatten)]
    pub(super) task: Task,
    assignee_name: Option<String>,
}

async fn detail(conn: &mut PgConnection, access: &Access, task: &Task) -> Result<Value> {
    let name: Option<String> = match task.assignee_id() {
        Some(id) => {
            sqlx::query_scalar(
                "SELECT u.name FROM memberships m JOIN users u ON u.id = m.user_id
                                       WHERE m.organisation_id = $1 AND m.id = $2",
            )
            .bind(access.organisation_id)
            .bind(id)
            .fetch_optional(conn)
            .await?
        }
        None => None,
    };
    Ok(task.detail(name.as_deref()))
}

#[derive(FromRow)]
struct PreviewRow {
    id: i64,
    title: String,
    position: i32,
    state: String,
    assignee_membership_id: Option<i64>,
    assignee_name: Option<String>,
}

pub async fn preview(
    conn: &mut PgConnection,
    access: &Access,
    order_id: i64,
) -> Result<Vec<Value>> {
    let mut query = Query::new(
        "SELECT t.id, t.title, t.position, t.state, t.assignee_membership_id, u.name AS assignee_name FROM tasks t",
    );
    query
        .push(ASSIGNEE_JOIN)
        .push("WHERE t.organisation_id = ")
        .push_bind(access.organisation_id)
        .push(" AND t.work_order_id = ")
        .push_bind(order_id)
        .push(TASK_ORDER)
        .push(" LIMIT 10");
    let rows: Vec<PreviewRow> = query.build_query_as().fetch_all(conn).await?;
    Ok(rows.into_iter().map(|row| json!({
        "id": row.id.to_string(), "title": row.title, "position": row.position, "state": row.state,
        "assignee": assignee_ref(row.assignee_membership_id, row.assignee_name.as_deref()),
    })).collect())
}

pub(super) async fn find(conn: &mut PgConnection, access: &Access, id: i64) -> Result<NamedTask> {
    let mut query = Query::new(
        "SELECT t.*, u.name AS assignee_name FROM tasks t
        JOIN work_orders w ON w.organisation_id = t.organisation_id AND w.id = t.work_order_id",
    );
    query
        .push(ASSIGNEE_JOIN)
        .push("WHERE t.organisation_id = ")
        .push_bind(access.organisation_id)
        .push(" AND t.id = ")
        .push_bind(id);
    visible_order(&mut query, access);
    query
        .build_query_as()
        .fetch_optional(conn)
        .await?
        .ok_or_else(|| Kind::NotFound.into())
}

async fn lock_order_for_task(
    conn: &mut PgConnection,
    access: &Access,
    id: i64,
) -> Result<(Task, Order)> {
    let order_id = find(conn, access, id).await?.task.work_order_id;
    let order = orders::lock(conn, access, order_id).await?;
    let task = find(conn, access, id).await?.task;
    Ok((task, order))
}

pub async fn visible_selected(
    conn: &mut PgConnection,
    access: &Access,
    ids: &[i64],
) -> Result<Vec<Task>> {
    let mut query = Query::new(
        "SELECT t.* FROM tasks t
        JOIN work_orders w ON w.organisation_id = t.organisation_id AND w.id = t.work_order_id
        WHERE t.organisation_id = ",
    );
    query
        .push_bind(access.organisation_id)
        .push(" AND t.id = ANY(")
        .push_bind(ids)
        .push(")");
    visible_order(&mut query, access);
    query.push(" ORDER BY t.id");
    let tasks = query.build_query_as().fetch_all(conn).await?;
    guard(ids.len() == tasks.len(), Kind::NotFound)?;
    Ok(tasks)
}

pub async fn unfinished(
    conn: &mut PgConnection,
    access: &Access,
    order_id: i64,
) -> Result<Vec<Task>> {
    Ok(sqlx::query_as(
        "SELECT * FROM tasks WHERE organisation_id = $1 AND work_order_id = $2
                       AND state IN ('to_do', 'in_progress', 'blocked') ORDER BY id",
    )
    .bind(access.organisation_id)
    .bind(order_id)
    .fetch_all(conn)
    .await?)
}

pub async fn list(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    let (mut tx, access) = read_scope(&state, &actor, &uri).await?;
    let order_id = wire::path_id(&uri, 4, "workOrderId")?;
    orders::find(&mut tx, &access, order_id).await?;
    let params = PageQuery::read(&uri, false)?;
    let result: Page<NamedTask> = page(
        &mut tx,
        &params,
        "SELECT t.*, u.name AS assignee_name ",
        |query| {
            query
                .push("FROM tasks t")
                .push(ASSIGNEE_JOIN)
                .push("WHERE t.organisation_id = ")
                .push_bind(access.organisation_id)
                .push(" AND t.work_order_id = ")
                .push_bind(order_id);
        },
        TASK_ORDER,
    )
    .await?;
    tx.commit().await?;
    Ok(Json(
        result.map(|row| row.task.detail(row.assignee_name.as_deref())),
    ))
}

pub async fn get(State(state): State<AppState>, actor: SignedIn, uri: Uri) -> Result<Json<Value>> {
    let (mut tx, access) = read_scope(&state, &actor, &uri).await?;
    let row = find(&mut tx, &access, wire::path_id(&uri, 4, "taskId")?).await?;
    wire::no_query(&uri)?;
    tx.commit().await?;
    Ok(Json(row.task.detail(row.assignee_name.as_deref())))
}

struct Input {
    title: Option<String>,
    description: Option<Option<String>>,
    position: Option<i32>,
    estimated_minutes: Option<i32>,
    hourly_rate_minor: Option<i64>,
    assignee_id: Option<Option<i64>>,
    scheduled_start: Option<Option<DateTime<Utc>>>,
    scheduled_end: Option<Option<DateTime<Utc>>>,
}

impl Input {
    fn read(fields: &mut Fields, create: bool) -> Self {
        Self {
            title: fields.read(create, "title", input::name),
            description: fields.optional("description", wire::nullable(input::description)),
            position: fields.read(create, "position", |value| {
                wire::bounded_integer(value, 1, 1_000_000)
            }),
            estimated_minutes: fields.read(create, "estimatedMinutes", input::minutes),
            hourly_rate_minor: fields.read(create, "hourlyRateMinor", |value| {
                input::minor(value, 1_000_000_000)
            }),
            assignee_id: fields.optional("assigneeId", wire::nullable(wire::record_id)),
            scheduled_start: fields.optional("scheduledStart", wire::nullable(input::instant)),
            scheduled_end: fields.optional("scheduledEnd", wire::nullable(input::instant)),
        }
    }

    fn has_details(&self) -> bool {
        self.title.is_some()
            || self.description.is_some()
            || self.position.is_some()
            || self.estimated_minutes.is_some()
            || self.hourly_rate_minor.is_some()
    }

    fn assignment(&self, current: Assignment) -> Result<Assignment> {
        input::combination(self.scheduled_start.is_some() == self.scheduled_end.is_some())?;
        let assignment = Assignment {
            assignee_membership_id: self.assignee_id.unwrap_or(current.assignee_membership_id),
            scheduled_start: self.scheduled_start.unwrap_or(current.scheduled_start),
            scheduled_end: self.scheduled_end.unwrap_or(current.scheduled_end),
        };
        input::combination(
            match (assignment.scheduled_start, assignment.scheduled_end) {
                (None, None) => true,
                (Some(start), Some(end)) => {
                    assignment.assignee_membership_id.is_some() && start < end
                }
                _ => false,
            },
        )?;
        Ok(assignment)
    }

    fn apply_details(self, task: &mut Task) {
        if let Some(value) = self.title {
            task.title = value;
        }
        if let Some(value) = self.description {
            task.description = value;
        }
        if let Some(value) = self.position {
            task.position = value;
        }
        if let Some(value) = self.estimated_minutes {
            task.estimated_minutes = value;
        }
        if let Some(value) = self.hourly_rate_minor {
            task.hourly_rate_minor = value;
        }
    }
}

pub async fn create(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let (mut tx, access) = write_scope(&state, &actor, request.uri()).await?;
    let mut order = orders::lock(
        &mut tx,
        &access,
        wire::path_id(request.uri(), 4, "workOrderId")?,
    )
    .await?;
    order.require_manage(&access)?;

    let mut fields = Fields::new(body(request).await?)?;
    let input = Input::read(&mut fields, true);
    fields.finish()?;
    let assignment = input.assignment(Assignment::default())?;
    if let Some(id) = assignment.assignee_membership_id {
        resolve_membership(&mut tx, &access, id).await?;
    }

    let project = projects::lock(&mut tx, &access, order.project_id()).await?;
    project.ensure_active()?;
    order.ensure_open()?;
    let estimated_minutes = input
        .estimated_minutes
        .expect("validated estimated minutes");
    let hourly_rate_minor = input.hourly_rate_minor.expect("validated hourly rate");
    if let Some(id) = assignment.assignee_membership_id {
        lock_memberships(&mut tx, &access, [Some(id)]).await?;
        check_eligibility(&mut tx, &access, id, "be_assigned_tasks").await?;
    }
    if order.approved_at.is_some() {
        project
            .check_budget(
                &mut tx,
                &access,
                value(estimated_minutes, hourly_rate_minor),
                None,
            )
            .await?;
    }
    assignment.guard_overlap(&mut tx, &access, None).await?;

    let activity = access.activity();
    let task: Task = sqlx::query_as(
        "INSERT INTO tasks (organisation_id, work_order_id, title, description, position, estimated_minutes,
                            hourly_rate_minor, assignee_membership_id, scheduled_start, scheduled_end, created_at, updated_at)
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $11) RETURNING *",
    ).bind(access.organisation_id).bind(order.id()).bind(input.title.expect("validated title")).bind(input.description.flatten())
        .bind(input.position.expect("validated position")).bind(estimated_minutes).bind(hourly_rate_minor)
        .bind(assignment.assignee_membership_id).bind(assignment.scheduled_start).bind(assignment.scheduled_end)
        .bind(activity.at).fetch_one(&mut *tx).await?;
    activity
        .record_work(
            &mut tx,
            "task",
            task.id(),
            Change::Created(task.values()),
            task.ancestry(),
        )
        .await?;
    order.advance_for_task(&mut tx, &activity, false).await?;
    let result = detail(&mut tx, &access, &task).await?;
    let mut batch = Batch::default();
    batch.add(
        EventType::TaskAssigned,
        task.id(),
        &order,
        Some(&task),
        [task.assignee_id()],
    );
    batch.enqueue(&mut tx, &activity).await?;
    tx.commit().await?;
    Ok(created(&access, "tasks", task.id(), Some(result)))
}

pub async fn update(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let (mut tx, access) = write_scope(&state, &actor, request.uri()).await?;
    let id = wire::path_id(request.uri(), 4, "taskId")?;
    let (mut task, mut order) = lock_order_for_task(&mut tx, &access, id).await?;
    order.require_manage(&access)?;

    let mut fields = Fields::new(body(request).await?)?;
    let version = fields.required("version", wire::version);
    let input = Input::read(&mut fields, false);
    fields.finish()?;
    input::combination(
        input.has_details()
            || input.assignee_id.is_some()
            || input.scheduled_start.is_some()
            || input.scheduled_end.is_some(),
    )?;
    let assignment = input.assignment(task.assignment)?;
    if let Some(Some(id)) = input.assignee_id {
        resolve_membership(&mut tx, &access, id).await?;
    }

    task.versioned.check(version.expect("validated version"))?;
    let project = projects::lock(&mut tx, &access, order.project_id()).await?;
    project.ensure_active()?;
    order.ensure_open()?;
    guard(
        task.state == "to_do"
            || (matches!(task.state.as_str(), "in_progress" | "blocked")
                && !input.has_details()
                && assignment.assignee_membership_id.is_some()),
        Kind::LifecycleConflict,
    )?;

    let before = task.clone();
    task.assignment = assignment;
    input.apply_details(&mut task);
    let assignment_changed = task.assignment != before.assignment;
    if assignment_changed {
        lock_memberships(&mut tx, &access, [before.assignee_id(), task.assignee_id()]).await?;
        if let Some(id) = task
            .assignee_id()
            .filter(|_| task.assignee_id() != before.assignee_id())
        {
            check_eligibility(&mut tx, &access, id, "be_assigned_tasks").await?;
        }
    }
    if order.approved_at.is_some()
        && (task.estimated_minutes != before.estimated_minutes
            || task.hourly_rate_minor != before.hourly_rate_minor)
    {
        let delta = value(task.estimated_minutes, task.hourly_rate_minor)
            - value(before.estimated_minutes, before.hourly_rate_minor);
        project.check_budget(&mut tx, &access, delta, None).await?;
    }
    if assignment_changed {
        assignment.guard_overlap(&mut tx, &access, Some(id)).await?;
    }

    let activity = access.activity();
    if task.save(&mut tx, &activity, &before, "updated").await? {
        order.advance_for_task(&mut tx, &activity, false).await?;
    }
    let result = if orders::remains_visible(&mut tx, &access, order.id()).await? {
        Some(detail(&mut tx, &access, &task).await?)
    } else {
        None
    };
    if task.assignee_id() != before.assignee_id() {
        let mut batch = Batch::default();
        batch.add(
            EventType::TaskUnassigned,
            task.id(),
            &order,
            Some(&task),
            [before.assignee_id()],
        );
        batch.add(
            EventType::TaskAssigned,
            task.id(),
            &order,
            Some(&task),
            [task.assignee_id()],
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
    let id = wire::path_id(request.uri(), 4, "taskId")?;
    let (mut task, mut order) = lock_order_for_task(&mut tx, &access, id).await?;
    let value = wire::transition_json(request, |action| {
        if ACTIONS.contains(&action) {
            guard(
                order.can_manage(&access)
                    || (action != "cancel" && task.assignee_id() == Some(access.id)),
                Kind::Forbidden,
            )?;
        }
        Ok(())
    })
    .await?;
    let mut fields = Fields::new(value)?;
    let version = fields.required("version", wire::version);
    let action = fields.required("action", |value| wire::choice(value, ACTIONS));
    let reason = match action.as_deref() {
        Some("block" | "cancel") => fields.required("reason", input::reason),
        _ => None,
    };
    let actual = if action.as_deref() == Some("finish") {
        fields.required("actualMinutes", input::minutes)
    } else {
        None
    };
    fields.finish()?;

    task.versioned.check(version.expect("validated version"))?;
    projects::lock(&mut tx, &access, order.project_id())
        .await?
        .ensure_active()?;
    order.ensure_open()?;
    let (allowed, state_name, action) = match action.as_deref().expect("validated action") {
        "start" => (
            task.state == "to_do" && task.assignee_id().is_some(),
            "in_progress",
            "started",
        ),
        "block" => (task.state == "in_progress", "blocked", "blocked"),
        "unblock" => (task.state == "blocked", "in_progress", "unblocked"),
        "finish" => (task.state == "in_progress", "done", "finished"),
        "cancel" => (
            UNFINISHED.contains(&task.state.as_str()),
            "cancelled",
            "cancelled",
        ),
        _ => unreachable!("validated action"),
    };
    guard(
        allowed && (order.state() != "draft" || (action == "cancelled" && task.state == "to_do")),
        Kind::LifecycleConflict,
    )?;

    lock_memberships(&mut tx, &access, [task.assignee_id()]).await?;
    let before = task.clone();
    task.state = state_name.to_owned();
    task.actual_minutes = actual;
    if let Some(reason) = reason {
        task.last_reason = Some(reason);
    }
    let activity = access.activity();
    task.save(&mut tx, &activity, &before, action).await?;
    order
        .advance_for_task(&mut tx, &activity, action == "started")
        .await?;
    let result = detail(&mut tx, &access, &task).await?;
    if action == "blocked" {
        let mut batch = Batch::default();
        batch.add(
            EventType::TaskBlocked,
            task.id(),
            &order,
            Some(&task),
            [Some(order.owner_id())],
        );
        batch.enqueue(&mut tx, &activity).await?;
    }
    tx.commit().await?;
    Ok(Json(result))
}

#[derive(FromRow)]
struct DeletedAttachment {
    id: i64,
    uploader_membership_id: i64,
    object_key: String,
    file_name: String,
    media_type: String,
    size_bytes: i32,
}

async fn delete_children(conn: &mut PgConnection, task: &Task, activity: &Activity) -> Result<()> {
    let comments: Vec<(i64, i64)> = sqlx::query_as(
        "DELETE FROM comments WHERE organisation_id = $1 AND task_id = $2 RETURNING id, author_membership_id",
    ).bind(activity.organisation_id).bind(task.id()).fetch_all(&mut *conn).await?;
    let attachments: Vec<DeletedAttachment> = sqlx::query_as(
        "DELETE FROM attachments WHERE organisation_id = $1 AND task_id = $2
         RETURNING id, uploader_membership_id, object_key, file_name, media_type, size_bytes",
    )
    .bind(activity.organisation_id)
    .bind(task.id())
    .fetch_all(&mut *conn)
    .await?;
    let parent = json!({"type": "task", "id": task.id().to_string()});
    let ancestry = || WorkAncestry {
        parent_type: "task",
        parent_id: task.id(),
        work_order_id: Some(task.work_order_id),
    };
    for (id, author_id) in comments {
        activity
            .record_work(
                conn,
                "comment",
                id,
                Change::Deleted(json!({"parent": parent, "authorId": author_id.to_string()})),
                ancestry(),
            )
            .await?;
    }
    for attachment in attachments {
        activity.record_work(conn, "attachment", attachment.id, Change::Deleted(json!({
            "parent": parent, "uploaderId": attachment.uploader_membership_id.to_string(),
            "fileName": attachment.file_name, "mediaType": attachment.media_type, "sizeBytes": attachment.size_bytes,
        })), ancestry()).await?;
        jobs::enqueue(conn, Job::DeleteFile(attachment.object_key)).await?;
    }
    Ok(())
}

pub async fn delete(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<StatusCode> {
    let (mut tx, access) = write_scope(&state, &actor, &uri).await?;
    let id = wire::path_id(&uri, 4, "taskId")?;
    let (task, mut order) = lock_order_for_task(&mut tx, &access, id).await?;
    order.require_manage(&access)?;
    task.versioned.check(wire::delete_version(&uri)?)?;
    projects::lock(&mut tx, &access, order.project_id())
        .await?
        .ensure_active()?;
    guard(
        order.state() == "draft" && task.state == "to_do",
        Kind::LifecycleConflict,
    )?;
    lock_memberships(&mut tx, &access, [task.assignee_id()]).await?;

    let activity = access.activity();
    delete_children(&mut tx, &task, &activity).await?;
    sqlx::query("DELETE FROM tasks WHERE organisation_id = $1 AND id = $2")
        .bind(access.organisation_id)
        .bind(task.id())
        .execute(&mut *tx)
        .await?;
    activity
        .record_work(
            &mut tx,
            "task",
            task.id(),
            Change::Deleted(task.values()),
            task.ancestry(),
        )
        .await?;
    order.advance_for_task(&mut tx, &activity, false).await?;
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}
