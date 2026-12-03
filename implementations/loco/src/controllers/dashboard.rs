use axum::{Json, extract::State, http::Uri, routing::get};
use loco_rs::{app::AppContext, controller::Routes};
use sea_orm::{
    ColumnTrait, EntityTrait, PaginatorTrait, QueryFilter, QuerySelect, QueryTrait, sea_query::Expr,
};
use serde_json::{Map, Value, json};

use crate::{
    auth::SignedIn,
    clock, directory,
    models::{customer, project, task, work_order},
    problem::Result,
    repository, responses, wire, work,
};

pub fn routes() -> Routes {
    Routes::new().add("/organisations/{organisationId}/dashboard", get(show))
}

fn counts(states: &[&str], rows: Vec<(String, i64)>) -> Map<String, Value> {
    let mut counts: Map<_, _> = states
        .iter()
        .map(|state| (state.to_string(), json!(0)))
        .collect();
    counts.extend(rows.into_iter().map(|(state, count)| (state, json!(count))));
    counts
}

async fn show(State(ctx): State<AppContext>, actor: SignedIn, uri: Uri) -> Result<Json<Value>> {
    let organisation = super::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    wire::no_query(&uri)?;
    let (at, today) = clock::observation(&ctx, &tx, organisation).await?;
    let customers = work::visible_customers(&access).filter(customer::Column::State.eq("active"));
    let projects = work::visible_projects(&access)
        .filter(project::Column::State.eq("active"))
        .filter(
            project::Column::CustomerId.in_subquery(
                customers
                    .clone()
                    .select_only()
                    .column(customer::Column::Id)
                    .into_query(),
            ),
        );
    let orders = work::visible_orders(&access).filter(
        work_order::Column::ProjectId.in_subquery(
            projects
                .clone()
                .select_only()
                .column(project::Column::Id)
                .into_query(),
        ),
    );
    let tasks = task::Entity::find()
        .filter(task::Column::OrganisationId.eq(organisation))
        .filter(
            task::Column::WorkOrderId.in_subquery(
                orders
                    .clone()
                    .select_only()
                    .column(work_order::Column::Id)
                    .into_query(),
            ),
        );
    let customer_count = customers.count(&tx).await?;
    let project_count = projects.count(&tx).await?;
    let overdue = orders
        .clone()
        .filter(work_order::Column::State.is_in(work::OPEN_ORDERS.iter().copied()))
        .filter(work_order::Column::DueDate.lt(today))
        .count(&tx)
        .await?;
    let orders = orders
        .select_only()
        .column(work_order::Column::State)
        .expr(Expr::cust("count(*) AS total"))
        .group_by(work_order::Column::State)
        .into_tuple::<(String, i64)>()
        .all(&tx)
        .await?;
    let tasks = tasks
        .select_only()
        .column(task::Column::State)
        .expr(Expr::cust("count(*) AS total"))
        .group_by(task::Column::State)
        .into_tuple::<(String, i64)>()
        .all(&tx)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({
        "asOf": responses::instant(at.fixed_offset()),
        "activeCustomerCount": customer_count, "activeProjectCount": project_count,
        "workOrderCountsByState": counts(work::ORDER_STATES, orders),
        "taskCountsByState": counts(&["to_do", "in_progress", "blocked", "done", "cancelled"], tasks),
        "overdueWorkOrderCount": overdue,
    })))
}
