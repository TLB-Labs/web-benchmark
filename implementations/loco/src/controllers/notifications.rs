use std::collections::BTreeMap;

use axum::{
    Json,
    extract::{Request, State},
    http::{StatusCode, Uri},
    routing::{get, patch},
};
use loco_rs::{app::AppContext, controller::Routes};
use sea_orm::{
    ColumnTrait, EntityTrait, QueryFilter, QueryOrder, Select, SelectExt, TransactionTrait,
    sea_query::Expr,
};
use serde_json::{Value, json};

use crate::{
    auth::SignedIn,
    directory,
    models::{notification, notification_event},
    problem::{Kind, Result},
    repository, responses,
    wire::{self, Fields, Page, PageQuery},
    work::{self, views},
};

pub fn routes() -> Routes {
    Routes::new()
        .add(
            "/organisations/{organisationId}/notifications",
            get(index).patch(mark_all),
        )
        .add(
            "/organisations/{organisationId}/notifications/{notificationId}",
            patch(mark_one),
        )
}

fn recipient(organisation: i64, id: i64) -> Select<notification::Entity> {
    notification::Entity::find()
        .filter(notification::Column::OrganisationId.eq(organisation))
        .filter(notification::Column::RecipientMembershipId.eq(id))
}

async fn index(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    let organisation = super::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    let (page, filters) = PageQuery::with_filters(
        &uri,
        &[("read", |value| {
            wire::choice(json!(value), &["true", "false"]).map(|_| ())
        })],
    )?;
    let mut query = recipient(organisation, access.membership.id);
    match filters.get("read").map(String::as_str) {
        Some("true") => query = query.filter(notification::Column::ReadAt.is_not_null()),
        Some("false") => query = query.filter(notification::Column::ReadAt.is_null()),
        _ => {}
    }
    let (query, total) = work::count_page(&tx, query, &page).await?;
    let rows = query
        .order_by_desc(notification::Column::CreatedAt)
        .order_by_asc(Expr::cust(r#"notifications.id::text COLLATE "C""#))
        .all(&tx)
        .await?;
    let actors = views::membership_references(
        &tx,
        organisation,
        rows.iter().filter_map(|row| row.actor_membership_id),
    )
    .await?;
    let mut events: BTreeMap<i64, Vec<Value>> = BTreeMap::new();
    if !rows.is_empty() {
        for event in notification_event::Entity::find()
            .filter(notification_event::Column::OrganisationId.eq(organisation))
            .filter(notification_event::Column::NotificationId.is_in(rows.iter().map(|row| row.id)))
            .order_by_asc(notification_event::Column::Position)
            .all(&tx)
            .await?
        {
            events.entry(event.notification_id).or_default().push(json!({
                "type": event.event,
                "record": {"type": event.record_type, "id": event.record_id.to_string()},
                "workOrderNumber": event.work_order_number, "workOrderTitle": event.work_order_title,
                "taskTitle": event.task_title,
            }));
        }
    }
    let items = rows
        .into_iter()
        .map(|row| {
            let actor = match row.actor_membership_id {
                Some(id) => views::membership_reference(&actors, id)?.clone(),
                None => json!({"type": "worker"}),
            };
            Ok(responses::record(
                row.id,
                row.created_at,
                row.updated_at,
                json!({
                    "actor": actor, "occurredAt": responses::instant(row.event_at),
                    "events": events.remove(&row.id).unwrap_or_default(),
                    "readAt": row.read_at.map(responses::instant),
                }),
            ))
        })
        .collect::<Result<Vec<_>>>()?;
    tx.commit().await?;
    Ok(Json(page.page(items, total)))
}

async fn mark_all(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<StatusCode> {
    mark(&ctx, actor, request, false).await
}

async fn mark_one(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<StatusCode> {
    mark(&ctx, actor, request, true).await
}

async fn mark(
    ctx: &AppContext,
    actor: SignedIn,
    request: Request,
    one: bool,
) -> Result<StatusCode> {
    let organisation = super::organisation_id(request.uri())?;
    let tx = ctx.db.begin().await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    let mut update = notification::Entity::update_many()
        .filter(notification::Column::OrganisationId.eq(organisation))
        .filter(notification::Column::RecipientMembershipId.eq(access.membership.id))
        .filter(notification::Column::ReadAt.is_null());
    if one {
        let id = wire::path_id(request.uri(), 4, "notificationId")?;
        if !recipient(organisation, access.membership.id)
            .filter(notification::Column::Id.eq(id))
            .exists(&tx)
            .await?
        {
            return Err(Kind::NotFound.into());
        }
        update = update.filter(notification::Column::Id.eq(id));
    }
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    fields.required("read", |value| match value {
        Value::Bool(true) => Ok(()),
        Value::Bool(false) => Err("invalid_value"),
        _ => Err("invalid_type"),
    });
    fields.finish()?;
    let at = repository::command_time();
    update
        .col_expr(notification::Column::ReadAt, Expr::value(at))
        .col_expr(notification::Column::UpdatedAt, Expr::value(at))
        .exec(&tx)
        .await?;
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}
