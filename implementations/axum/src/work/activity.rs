use axum::{Json, extract::State, http::Uri};
use chrono::{DateTime, Utc};
use serde_json::{Value, json};
use sqlx::FromRow;

use super::{Query, input, instant, read_scope, restrict_to_visible_orders};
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

fn activity_visibility(query: &mut Query, access: &Access) -> Vec<&'static str> {
    let mut branches = if access.grants("see_all_work") {
        vec![
            "a.record_type IN ('organisation', 'membership', 'role', 'customer', 'project', 'work_order', 'task', 'comment', 'attachment')",
        ]
    } else {
        query
            .push(
                "WITH visible_orders AS (
                SELECT w.id, w.project_id FROM work_orders w WHERE w.organisation_id = ",
            )
            .push_bind(access.organisation_id);
        restrict_to_visible_orders(query, access);
        query
            .push(
                "), visible_projects AS (
                SELECT p.id, p.customer_id FROM projects p WHERE p.organisation_id = ",
            )
            .push_bind(access.organisation_id)
            .push(" AND p.id IN (SELECT project_id FROM visible_orders)) ");
        vec![
            "a.record_type IN ('organisation', 'membership', 'role')",
            "a.record_type = 'customer' AND a.record_id IN (SELECT customer_id FROM visible_projects)",
            "a.record_type = 'project' AND a.record_id IN (SELECT id FROM visible_projects)",
            "a.record_type = 'work_order' AND a.record_id IN (SELECT id FROM visible_orders)",
            "a.record_type = 'attachment' AND a.parent_type = 'project'
                AND a.parent_id IN (SELECT id FROM visible_projects)",
            "a.record_type IN ('task', 'comment', 'attachment') AND a.work_order_id IS NOT NULL
                AND a.parent_type IS DISTINCT FROM 'project'
                AND a.work_order_id IN (SELECT id FROM visible_orders)",
        ]
    };
    if access.grants("see_reports") {
        query
            .push(if access.grants("see_all_work") {
                "WITH"
            } else {
                ","
            })
            .push(" visible_reports AS (SELECT id FROM reports WHERE organisation_id = ")
            .push_bind(access.organisation_id)
            .push(" AND requester_membership_id = ")
            .push_bind(access.id)
            .push(") ");
        branches
            .push("a.record_type = 'report' AND a.record_id IN (SELECT id FROM visible_reports)");
    }
    branches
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
    };
    let mut count = Query::new("");
    let branches = activity_visibility(&mut count, &access);
    count.push("SELECT sum(total)::bigint FROM (");
    for (index, branch) in branches.iter().enumerate() {
        if index > 0 {
            count.push(" UNION ALL ");
        }
        count.push("SELECT count(*) AS total");
        from_where(&mut count);
        count.push(" AND ").push(*branch);
    }
    count.push(") counts");
    let total = count.build_query_scalar().fetch_one(&mut *tx).await?;

    // Resolve actor names only for the selected page.
    let mut rows = Query::new("");
    let branches = activity_visibility(&mut rows, &access);
    rows.push("SELECT a.*, u.name AS actor_name FROM (SELECT a.*");
    from_where(&mut rows);
    rows.push(" AND (").push(branches.join(" OR ")).push(")");
    rows.push(" ORDER BY a.occurred_at DESC, a.id::text COLLATE \"C\" OFFSET ")
        .push_bind(pagination.offset)
        .push(" LIMIT ")
        .push_bind(pagination.limit)
        .push(
            ") a JOIN memberships m
            ON m.organisation_id = a.organisation_id AND m.id = a.actor_membership_id
            JOIN users u ON u.id = m.user_id
            ORDER BY a.occurred_at DESC, a.id::text COLLATE \"C\"",
        );
    let items = rows
        .build_query_as::<ActivityRecord>()
        .fetch_all(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(Json(
        pagination.page(items, total).map(|row| row.render(&access)),
    ))
}
