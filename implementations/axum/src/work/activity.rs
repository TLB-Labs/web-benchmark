use axum::{Json, extract::State, http::Uri};
use chrono::{DateTime, Utc};
use serde_json::{Value, json};
use sqlx::FromRow;

use super::{
    Query, input, instant, page, read_scope, visible_customer, visible_order, visible_project,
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
            .push(
                " OR (a.record_type = 'report' AND EXISTS (
            SELECT 1 FROM reports r WHERE r.organisation_id = a.organisation_id
              AND r.id = a.record_id AND r.requester_membership_id = ",
            )
            .push_bind(access.id)
            .push("))");
    }
    query.push(" OR (a.record_type = 'customer' AND EXISTS (
        SELECT 1 FROM customers c WHERE c.organisation_id = a.organisation_id AND c.id = a.record_id");
    visible_customer(query, access);
    query.push(")) OR ((a.record_type = 'project' OR (a.record_type = 'attachment' AND a.parent_type = 'project'))
        AND EXISTS (SELECT 1 FROM projects p WHERE p.organisation_id = a.organisation_id
        AND p.id = CASE WHEN a.record_type = 'project' THEN a.record_id ELSE a.parent_id END");
    visible_project(query, access);
    query.push(")) OR (a.record_type IN ('work_order','task','comment','attachment') AND EXISTS (
        SELECT 1 FROM work_orders w WHERE w.organisation_id = a.organisation_id
        AND w.id = CASE WHEN a.record_type = 'work_order' THEN a.record_id ELSE a.work_order_id END");
    visible_order(query, access);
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
    let rows = page::<ActivityRecord>(
        &mut tx,
        &pagination,
        "SELECT a.*, u.name AS actor_name ",
        |query| {
            query
                .push(
                    "FROM activity_records a JOIN memberships m
                ON m.organisation_id = a.organisation_id AND m.id = a.actor_membership_id
                JOIN users u ON u.id = m.user_id WHERE a.organisation_id = ",
                )
                .push_bind(access.organisation_id);
            if let Some(kind) = kind {
                query.push(" AND a.record_type = ").push_bind(kind.clone());
            }
            if let Some(id) = id {
                query.push(" AND a.record_id = ").push_bind(id);
            }
            visible_activity(query, &access);
        },
        " ORDER BY a.occurred_at DESC, a.id::text COLLATE \"C\"",
    )
    .await?;
    tx.commit().await?;
    Ok(Json(rows.map(|row| row.render(&access))))
}
