use axum::{Json, extract::State, http::Uri};
use chrono::{DateTime, Utc};
use serde_json::{Value, json};
use sqlx::FromRow;

use super::{
    Query, input, instant, read_scope, restrict_to_visible_orders, visible_customer, visible_project,
};
use crate::{
    AppState,
    auth::SignedIn,
    db::{Record, Reference},
    directory::Access,
    problem::{FieldError, Kind, Problem, Result},
    wire::{Page, PageQuery},
};

const TYPES: &[&str] = &[
    "organisation",
    "membership",
    "role",
    "customer",
    "project",
    "work_order",
    "task",
    "comment",
    "attachment",
    "report",
];

#[derive(FromRow)]
struct ActivityRecord {
    #[sqlx(flatten)]
    record: Record,
    actor_membership_id: i64,
    actor_name: String,
    record_type: String,
    record_id: i64,
    action: String,
    occurred_at: DateTime<Utc>,
    before_values: Option<Value>,
    after_values: Option<Value>,
}

impl ActivityRecord {
    fn render(mut self, access: &Access) -> Value {
        if self.record_type == "membership" && !access.grants("manage_memberships") {
            for values in [&mut self.before_values, &mut self.after_values]
                .into_iter()
                .flatten()
            {
                if let Some(fields) = values.as_object_mut() {
                    fields.remove("email");
                }
            }
        }
        let mut value = json!(self.record);
        value.as_object_mut().expect("record object").extend(
            json!({
                "actor": Reference { id: self.actor_membership_id, name: &self.actor_name },
                "record": {"type": self.record_type, "id": self.record_id.to_string()},
                "action": self.action,
                "occurredAt": instant(Some(self.occurred_at)),
                "before": self.before_values,
                "after": self.after_values,
            })
            .as_object()
            .expect("activity object")
            .clone(),
        );
        value
    }
}

fn visible_activity(query: &mut Query, access: &Access) {
    query.push(" AND (a.record_type IN ('organisation', 'membership', 'role')");
    if access.grants("see_reports") {
        query
            .push(" OR (a.record_type = 'report' AND a.record_id IN (
                SELECT r.id FROM reports r WHERE r.organisation_id = ")
            .push_bind(access.organisation_id)
            .push(" AND r.requester_membership_id = ")
            .push_bind(access.id)
            .push("))");
    }
    if access.grants("see_all_work") {
        // The retained work ancestry remains visible after a contribution is deleted.
        query.push(" OR a.record_type IN ('customer', 'project', 'work_order', 'task', 'comment', 'attachment'))");
        return;
    }
    query
        .push(" OR (a.record_type = 'customer' AND a.record_id IN (
            SELECT c.id FROM customers c WHERE c.organisation_id = ")
        .push_bind(access.organisation_id);
    visible_customer(query, access);
    query
        .push(")) OR ((a.record_type = 'project' OR (a.record_type = 'attachment' AND a.parent_type = 'project'))
            AND CASE WHEN a.record_type = 'project' THEN a.record_id ELSE a.parent_id END IN (
                SELECT p.id FROM projects p WHERE p.organisation_id = ")
        .push_bind(access.organisation_id);
    visible_project(query, access);
    query
        .push(")) OR (a.record_type IN ('work_order', 'task', 'comment', 'attachment')
            AND CASE WHEN a.record_type = 'work_order' THEN a.record_id ELSE a.work_order_id END IN (
                SELECT w.id FROM work_orders w WHERE w.organisation_id = ")
        .push_bind(access.organisation_id);
    restrict_to_visible_orders(query, access);
    query.push(")))");
}

pub async fn list(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    let (mut tx, access) = read_scope(&state, &actor, &uri).await?;
    access.require("see_activity_log")?;
    let (pagination, filters) = PageQuery::with_filters(
        &uri,
        &[
            ("recordType", |value| input::query_choice(value, TYPES)),
            ("recordId", input::query_id),
        ],
    )?;
    let kind = filters.get("recordType");
    let id = filters
        .get("recordId")
        .and_then(|value| value.parse::<i64>().ok());
    if id.is_some() && kind.is_none() {
        return Err(Problem::fields(
            Kind::InvalidParameters,
            vec![FieldError::new("query", "recordId", "invalid_combination")],
        ));
    }
    let from_where = |query: &mut Query| {
        query
            .push(" FROM activity_records a WHERE a.organisation_id = ")
            .push_bind(access.organisation_id);
        if let Some(kind) = kind {
            query.push(" AND a.record_type = ").push_bind(kind.clone());
        }
        if let Some(id) = id {
            query.push(" AND a.record_id = ").push_bind(id);
        }
        visible_activity(query, &access);
    };
    let mut count = Query::new("SELECT count(*)");
    from_where(&mut count);
    let total = count.build_query_scalar().fetch_one(&mut *tx).await?;

    // Resolve actor names only for the selected page.
    let mut rows = Query::new("SELECT a.*, u.name AS actor_name FROM (SELECT a.*");
    from_where(&mut rows);
    rows.push(" ORDER BY a.occurred_at DESC, a.id::text COLLATE \"C\" OFFSET ")
        .push_bind(pagination.offset)
        .push(" LIMIT ")
        .push_bind(pagination.limit)
        .push(") a JOIN memberships m
            ON m.organisation_id = a.organisation_id AND m.id = a.actor_membership_id
            JOIN users u ON u.id = m.user_id
            ORDER BY a.occurred_at DESC, a.id::text COLLATE \"C\"");
    let items = rows
        .build_query_as::<ActivityRecord>()
        .fetch_all(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(Json(pagination.page(items, total).map(|row| row.render(&access))))
}
