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
    models::{customer, project},
    problem::{Kind, Result},
    repository, responses,
    wire::{self, Page, PageQuery},
    work::{
        self,
        inputs::{CUSTOMER_FILTERS, CustomerInput},
        views,
    },
};

pub fn routes() -> Routes {
    Routes::new()
        .add(
            "/organisations/{organisationId}/customers",
            get(index).post(create),
        )
        .add(
            "/organisations/{organisationId}/customers/{customerId}",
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
    let (page, filters) = PageQuery::with_filters(&uri, CUSTOMER_FILTERS)?;
    let mut query = work::visible_customers(&access);
    let state = filters.get("state").map_or("active", String::as_str);
    if state != "all" {
        query = query.filter(customer::Column::State.eq(state));
    }
    if let Some(q) = filters.get("q") {
        query = query.filter(work::literal_substring(customer::Column::Name, q));
    }
    let (query, total) = work::count_page(&tx, query, &page).await?;
    let items = query
        .order_by_desc(customer::Column::CreatedAt)
        .order_by_asc(Expr::cust(r#"customers.id::text COLLATE "C""#))
        .all(&tx)
        .await?
        .iter()
        .map(|record| views::customer(record, false))
        .collect();
    tx.commit().await?;
    Ok(Json(page.page(items, total)))
}

async fn show(State(ctx): State<AppContext>, actor: SignedIn, uri: Uri) -> Result<Json<Value>> {
    let organisation = super::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    let id = wire::path_id(&uri, 4, "customerId")?;
    let record = work::visible_customers(&access)
        .filter(customer::Column::Id.eq(id))
        .one(&tx)
        .await?
        .ok_or(Kind::NotFound)?;
    wire::no_query(&uri)?;
    tx.commit().await?;
    Ok(Json(views::customer(&record, true)))
}

async fn create(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let organisation = super::organisation_id(request.uri())?;
    let (tx, _, access) = super::begin_write(&ctx.db, organisation, &actor).await?;
    access.require("manage_customers")?;
    wire::no_query(request.uri())?;
    let input = CustomerInput::read(wire::json(request).await?, true)?;
    let at = repository::command_time();
    let record = customer::ActiveModel {
        organisation_id: Set(organisation),
        name: Set(input.name.expect("validated name")),
        contact_name: Set(input.contact_name.flatten()),
        email: Set(input.email.flatten()),
        phone: Set(input.phone.flatten()),
        postal_address: Set(input.postal_address.flatten()),
        notes: Set(input.notes.flatten()),
        state: Set("active".into()),
        version: Set(1),
        created_at: Set(at),
        updated_at: Set(at),
        ..Default::default()
    }
    .insert(&tx)
    .await?;
    Activity::new(&tx, organisation, access.membership.id, at)
        .created("customer", record.id, views::customer_values(&record))
        .await?;
    tx.commit().await?;
    Ok(if access.allows("see_all_work") {
        responses::created(
            format!("/organisations/{organisation}/customers/{}", record.id),
            views::customer(&record, true),
        )
    } else {
        StatusCode::CREATED.into_response()
    })
}

async fn update(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Json<Value>> {
    let organisation = super::organisation_id(request.uri())?;
    let (tx, _, access) = super::begin_write(&ctx.db, organisation, &actor).await?;
    let id = wire::path_id(request.uri(), 4, "customerId")?;
    let current = work::visible_customers(&access)
        .filter(customer::Column::Id.eq(id))
        .lock_exclusive()
        .one(&tx)
        .await?
        .ok_or(Kind::NotFound)?;
    access.require("manage_customers")?;
    wire::no_query(request.uri())?;
    let input = CustomerInput::read(wire::json(request).await?, false)?;
    repository::check_version(current.version, input.version.expect("validated version"))?;
    let state = input.state.as_deref();
    if state == Some(current.state.as_str()) {
        tx.commit().await?;
        return Ok(Json(views::customer(&current, true)));
    }
    work::lifecycle(current.state == "active" || state == Some("active"))?;
    if state == Some("archived") {
        work::lifecycle(
            !work::projects(organisation)
                .filter(project::Column::CustomerId.eq(id))
                .filter(project::Column::State.ne("archived"))
                .exists(&tx)
                .await?,
        )?;
    }
    let action = match state {
        Some("archived") => "archived",
        Some("active") => "restored",
        _ => "updated",
    };
    let mut update: customer::ActiveModel = current.clone().into();
    use customer::Column::*;
    work::set(&mut update, State, input.state);
    work::set(&mut update, Name, input.name);
    work::set(&mut update, ContactName, input.contact_name);
    work::set(&mut update, Email, input.email);
    work::set(&mut update, Phone, input.phone);
    work::set(&mut update, PostalAddress, input.postal_address);
    work::set(&mut update, Notes, input.notes);
    let record = if update.is_changed() {
        let at = repository::command_time();
        update.version = Set(current.version + 1);
        update.updated_at = Set(at);
        let record = update.update(&tx).await?;
        Activity::new(&tx, organisation, access.membership.id, at)
            .changed(
                "customer",
                id,
                action,
                views::customer_values(&current),
                views::customer_values(&record),
            )
            .await?;
        record
    } else {
        current
    };
    tx.commit().await?;
    Ok(Json(views::customer(&record, true)))
}
