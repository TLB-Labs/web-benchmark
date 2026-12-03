use std::collections::BTreeMap;

use laravel::Result;
use laravel::auth::Authenticated;
use laravel::axum::extract::Request;
use laravel::db::{self, Builder, col};
use laravel::http::Response;
use laravel::model::Model;
use laravel::time::tz::TimeZoneDatabase;
use serde_json::json;

use crate::clock::{business_now, instant};
use crate::models::{Organisation, User};
use crate::problem::{Problem, json_response};
use crate::wire;

use super::models::{Customer, OPEN_ORDER_STATES, ORDER_STATES, Project, Task, WorkOrder};
use super::{read, required, visible_customers, visible_orders, visible_projects, visible_tasks};

const TASK_STATES: &[&str] = &["to_do", "in_progress", "blocked", "done", "cancelled"];

pub async fn show(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    read(user, request, |actor, request| async move {
        wire::no_query(request.uri())?;
        let organisation =
            required(Organisation::query(), actor.membership.organisation_id).await?;
        let now = business_now();
        let zone = TimeZoneDatabase::bundled()
            .get(&organisation.time_zone)
            .map_err(|_| Problem::Internal)?;
        let today = now.to_zoned_datetime(zone).date();
        let customers = visible_customers(&actor).filter(Customer::state.eq("active"));
        let projects = visible_projects(&actor).filter(
            Project::state.eq("active")
                & Project::customer_id.is_in(customers.clone().select_column(Customer::id)),
        );
        let orders = visible_orders(&actor)
            .filter(WorkOrder::project_id.is_in(projects.clone().select_column(Project::id)));
        let tasks = visible_tasks(&actor)
            .filter(Task::work_order_id.is_in(orders.clone().select_column(WorkOrder::id)));
        let overdue = orders
            .clone()
            .filter(
                WorkOrder::state.is_in(OPEN_ORDER_STATES)
                    & WorkOrder::due_date.is_not_null()
                    & WorkOrder::due_date.lt(today),
            )
            .count()
            .await?;
        Ok(json_response(
            200,
            json!({
                "asOf": instant(now), "activeCustomerCount": customers.count().await?,
                "activeProjectCount": projects.count().await?,
                "workOrderCountsByState": state_counts(orders, &ORDER_STATES).await?,
                "taskCountsByState": state_counts(tasks, TASK_STATES).await?,
                "overdueWorkOrderCount": overdue,
            }),
        ))
    })
    .await
}

async fn state_counts<M: Model>(
    query: Builder<M>,
    states: &[&str],
) -> Result<BTreeMap<String, i64>> {
    #[derive(db::FromRow)]
    struct Count {
        state: String,
        total: i64,
    }
    let rows: Vec<Count> = query
        .select_column(col("state"))
        .add_select([db::raw!("COUNT(*) AS total")])
        .group_by([col("state")])
        .get()
        .await?;
    let mut counts = states
        .iter()
        .map(|&state| (state.to_owned(), 0))
        .collect::<BTreeMap<_, _>>();
    counts.extend(rows.into_iter().map(|row| (row.state, row.total)));
    Ok(counts)
}
