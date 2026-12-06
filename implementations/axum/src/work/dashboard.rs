use axum::{Json, extract::State, http::Uri};
use serde_json::{Value, json};

use super::{
    Query, input::ORDER_STATES, instant, read_scope, restrict_to_visible_orders, today,
    visible_customer, visible_project,
};
use crate::{AppState, auth::SignedIn, problem::Result, wire};

pub async fn get(State(state): State<AppState>, actor: SignedIn, uri: Uri) -> Result<Json<Value>> {
    let (mut tx, access) = read_scope(&state, &actor, &uri).await?;
    wire::no_query(&uri)?;
    let local_date = today(&mut tx, &state, &access).await?;

    let mut query = Query::new(
        "WITH active_customers AS (
        SELECT c.id FROM customers c WHERE c.state = 'active' AND c.organisation_id = ",
    );
    query.push_bind(access.organisation_id);
    visible_customer(&mut query, &access);
    query
        .push(
            "), active_projects AS (
        SELECT p.id FROM projects p JOIN active_customers c ON c.id = p.customer_id
        WHERE p.state = 'active' AND p.organisation_id = ",
        )
        .push_bind(access.organisation_id);
    visible_project(&mut query, &access);
    query.push("), visible_orders AS (
        SELECT w.id, w.state, w.due_date FROM work_orders w JOIN active_projects p ON p.id = w.project_id
        WHERE w.organisation_id = ").push_bind(access.organisation_id);
    restrict_to_visible_orders(&mut query, &access);
    query.push(")
        SELECT (SELECT count(*) FROM active_customers),
               (SELECT count(*) FROM active_projects),
               COALESCE((SELECT jsonb_object_agg(state, total)
                   FROM (SELECT state, count(*) AS total FROM visible_orders GROUP BY state) grouped), '{}'),
               COALESCE((SELECT jsonb_object_agg(state, total) FROM (
                   SELECT t.state, count(*) AS total FROM tasks t JOIN visible_orders w ON w.id = t.work_order_id
                   WHERE t.organisation_id = ").push_bind(access.organisation_id);
    query
        .push(
            " GROUP BY t.state) grouped), '{}'),
               (SELECT count(*) FROM visible_orders
                   WHERE state IN ('draft', 'approved', 'in_progress') AND due_date < ",
        )
        .push_bind(local_date)
        .push(")");
    let (customers, projects, mut orders, mut tasks, overdue): (i64, i64, Value, Value, i64) =
        query.build_query_as().fetch_one(&mut *tx).await?;
    tx.commit().await?;
    for state in ORDER_STATES {
        orders
            .as_object_mut()
            .expect("state counts")
            .entry(*state)
            .or_insert(json!(0));
    }
    for state in ["to_do", "in_progress", "blocked", "done", "cancelled"] {
        tasks
            .as_object_mut()
            .expect("state counts")
            .entry(state)
            .or_insert(json!(0));
    }
    Ok(Json(json!({
        "asOf": instant(Some(state.business_now)),
        "activeCustomerCount": customers,
        "activeProjectCount": projects,
        "workOrderCountsByState": orders,
        "taskCountsByState": tasks,
        "overdueWorkOrderCount": overdue,
    })))
}
