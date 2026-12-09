use axum::{
    Json,
    extract::{Request, State},
    http::{StatusCode, Uri},
    response::{IntoResponse, Response},
    routing::get,
};
use loco_rs::{app::AppContext, controller::Routes};
use sea_orm::{
    ActiveModelTrait, ColumnTrait, QueryFilter, QueryOrder, QuerySelect, SelectExt, Set,
    sea_query::Expr,
};
use serde_json::Value;

use crate::{
    activity::Activity,
    auth::SignedIn,
    directory,
    models::{customer, project, work_order},
    problem::{Kind, Problem, Result},
    repository, responses,
    wire::{self, Page, PageQuery},
    work::{
        self,
        inputs::{PROJECT_FILTERS, ProjectInput},
        views,
    },
};

pub fn routes() -> Routes {
    Routes::new()
        .add(
            "/organisations/{organisationId}/projects",
            get(index).post(create),
        )
        .add(
            "/organisations/{organisationId}/projects/{projectId}",
            get(show).patch(update),
        )
}

async fn index(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    let organisation = super::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    let (page, filters) = PageQuery::with_filters(&uri, PROJECT_FILTERS)?;
    let mut query = work::visible_projects(&access);
    let state = filters.get("state").map_or("active", String::as_str);
    if state != "all" {
        query = query.filter(project::Column::State.eq(state));
    }
    if let Some(id) = filters.get("customerId").and_then(|v| wire::positive_id(v)) {
        query = query.filter(project::Column::CustomerId.eq(id));
    }
    let (query, total) = work::count_page(&tx, query, &page).await?;
    let rows = query
        .find_also_related(customer::Entity)
        .order_by_desc(project::Column::CreatedAt)
        .order_by_asc(Expr::cust(r#"projects.id::text COLLATE "C""#))
        .all(&tx)
        .await?;
    let items = rows
        .into_iter()
        .map(|(record, customer)| {
            let customer = customer.ok_or_else(|| Problem::internal("resolve project customer"))?;
            Ok(views::project_summary(&record, &customer))
        })
        .collect::<Result<Vec<_>>>()?;
    tx.commit().await?;
    Ok(Json(page.page(items, total)))
}

async fn show(State(ctx): State<AppContext>, actor: SignedIn, uri: Uri) -> Result<Json<Value>> {
    let organisation = super::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    let id = wire::path_id(&uri, 4, "projectId")?;
    let (record, customer) = work::visible_projects(&access)
        .filter(project::Column::Id.eq(id))
        .find_also_related(customer::Entity)
        .one(&tx)
        .await?
        .ok_or(Kind::NotFound)?;
    let customer = customer.ok_or_else(|| Problem::internal("resolve project customer"))?;
    wire::no_query(&uri)?;
    let body = views::project_detail(&tx, &record, &customer, &access).await?;
    tx.commit().await?;
    Ok(Json(body))
}

async fn create(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let organisation = super::organisation_id(request.uri())?;
    let (tx, _, access) = super::begin_write(&ctx.db, organisation, &actor).await?;
    access.require("manage_projects")?;
    wire::no_query(request.uri())?;
    let input = ProjectInput::read(wire::json(request).await?, true)?;
    let customer = work::visible_customers(&access)
        .filter(customer::Column::Id.eq(input.customer_id.expect("validated customer ID")))
        .lock_exclusive()
        .one(&tx)
        .await?
        .ok_or(Kind::NotFound)?;
    work::lifecycle(customer.state == "active")?;
    let at = repository::command_time();
    let record = project::ActiveModel {
        organisation_id: Set(organisation),
        customer_id: Set(customer.id),
        name: Set(input.name.expect("validated name")),
        description: Set(input.description.flatten()),
        budget_minor: Set(input.budget_minor.expect("validated budget")),
        state: Set("active".into()),
        version: Set(1),
        created_at: Set(at),
        updated_at: Set(at),
        ..Default::default()
    }
    .insert(&tx)
    .await?;
    Activity::new(&tx, organisation, access.membership.id, at)
        .created("project", record.id, views::project_values(&record))
        .await?;
    let response = if access.allows("see_all_work") {
        let body = views::project_detail(&tx, &record, &customer, &access).await?;
        responses::created(
            format!("/organisations/{organisation}/projects/{}", record.id),
            body,
        )
    } else {
        StatusCode::CREATED.into_response()
    };
    tx.commit().await?;
    Ok(response)
}

async fn update(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Json<Value>> {
    let organisation = super::organisation_id(request.uri())?;
    let (tx, _, access) = super::begin_write(&ctx.db, organisation, &actor).await?;
    let id = wire::path_id(request.uri(), 4, "projectId")?;
    let current = work::visible_projects(&access)
        .filter(project::Column::Id.eq(id))
        .lock_exclusive()
        .one(&tx)
        .await?
        .ok_or(Kind::NotFound)?;
    access.require("manage_projects")?;
    wire::no_query(request.uri())?;
    let input = ProjectInput::read(wire::json(request).await?, false)?;
    repository::check_version(current.version, input.version.expect("validated version"))?;
    let state = input.state.as_deref();
    let customer =
        work::customers(organisation).filter(customer::Column::Id.eq(current.customer_id));
    let customer = if state == Some("active") && current.state != "active" {
        customer.lock_shared()
    } else {
        customer
    };
    let customer = customer
        .one(&tx)
        .await?
        .ok_or_else(|| Problem::internal("resolve project customer"))?;
    if state == Some(current.state.as_str()) {
        let body = views::project_detail(&tx, &current, &customer, &access).await?;
        tx.commit().await?;
        return Ok(Json(body));
    }
    work::lifecycle(
        customer.state == "active" && (current.state == "active" || state == Some("active")),
    )?;
    if state == Some("archived") {
        work::lifecycle(
            !work::orders(organisation)
                .filter(work_order::Column::ProjectId.eq(id))
                .filter(work_order::Column::State.is_not_in(["closed", "cancelled"]))
                .exists(&tx)
                .await?,
        )?;
    }
    if let Some(budget) = input.budget_minor
        && budget < current.budget_minor
        && i128::from(budget) < views::committed(&tx, &current).await?
    {
        return Err(Kind::BudgetExceeded.into());
    }
    let action = match state {
        Some("archived") => "archived",
        Some("active") => "restored",
        _ => "updated",
    };
    let mut update: project::ActiveModel = current.clone().into();
    use project::Column::*;
    work::set(&mut update, State, input.state);
    work::set(&mut update, Name, input.name);
    work::set(&mut update, Description, input.description);
    work::set(&mut update, BudgetMinor, input.budget_minor);
    let record = if update.is_changed() {
        let at = repository::command_time();
        update.version = Set(current.version + 1);
        update.updated_at = Set(at);
        let record = update.update(&tx).await?;
        Activity::new(&tx, organisation, access.membership.id, at)
            .changed(
                "project",
                id,
                action,
                views::project_values(&current),
                views::project_values(&record),
            )
            .await?;
        record
    } else {
        current
    };
    let body = views::project_detail(&tx, &record, &customer, &access).await?;
    tx.commit().await?;
    Ok(Json(body))
}
