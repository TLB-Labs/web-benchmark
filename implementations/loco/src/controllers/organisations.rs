use axum::{
    Json,
    extract::{Request, State},
    http::Uri,
    routing::get,
};
use loco_rs::{app::AppContext, controller::Routes};
use sea_orm::{ActiveModelTrait, EntityTrait, Set};
use serde_json::Value;

use crate::{
    activity::Activity,
    auth::SignedIn,
    directory,
    models::organisation,
    problem::{Kind, Result},
    repository, responses,
    wire::{self, Fields},
};

pub fn routes() -> Routes {
    Routes::new().add("/organisations/{organisationId}", get(show).patch(update))
}

async fn show(State(ctx): State<AppContext>, actor: SignedIn, uri: Uri) -> Result<Json<Value>> {
    let id = super::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    directory::active(&tx, id, actor.user_id)
        .await?
        .ok_or(Kind::NotFound)?;
    wire::no_query(&uri)?;
    let record = organisation::Entity::find_by_id(id)
        .one(&tx)
        .await?
        .ok_or(Kind::NotFound)?;
    tx.commit().await?;
    Ok(Json(responses::organisation(&record)))
}

async fn update(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Json<Value>> {
    let id = super::organisation_id(request.uri())?;
    let (tx, current, access) = super::begin_write(&ctx.db, id, &actor).await?;
    access.require("update_organisation")?;
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    fields.require_change(&["name", "timeZone"]);
    let name = fields.optional("name", |value| wire::name(value, 120));
    let zone = fields.optional("timeZone", wire::time_zone);
    let version = fields.required("version", wire::version);
    fields.finish()?;
    repository::check_version(current.version, version.expect("validated version"))?;

    let name = name.unwrap_or_else(|| current.name.clone());
    let zone = zone.unwrap_or_else(|| current.time_zone.clone());
    if name == current.name && zone == current.time_zone {
        tx.commit().await?;
        return Ok(Json(responses::organisation(&current)));
    }

    let at = repository::command_time();
    let before = responses::organisation_values(&current);
    let mut update: organisation::ActiveModel = current.into();
    update.name = Set(name);
    update.time_zone = Set(zone);
    update.version = Set(version.expect("validated version") + 1);
    update.updated_at = Set(at);
    let record = update.update(&tx).await?;
    Activity {
        db: &tx,
        organisation_id: id,
        actor_id: access.membership.id,
        at,
    }
    .changed(
        "organisation",
        id,
        "updated",
        before,
        responses::organisation_values(&record),
    )
    .await?;
    tx.commit().await?;
    Ok(Json(responses::organisation(&record)))
}
