use axum::{
    Json,
    extract::{Request, State},
    http::Uri,
};
use serde::Serialize;
use serde_json::json;
use sqlx::{FromRow, PgConnection};

use super::Access;
use crate::{
    AppState,
    auth::SignedIn,
    db::{self, Changes, Versioned},
    problem::{Kind, Result},
    wire::{self, Fields},
};

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Settings {
    pub name: String,
    pub currency: String,
    pub time_zone: String,
}

impl Settings {
    pub fn read(fields: &mut Fields) -> Option<Self> {
        let name = fields.required("name", |value| wire::name(value, 120));
        let currency = fields.required("currency", |value| {
            wire::choice(value, &["EUR", "GBP", "JPY", "KWD", "USD"])
        });
        let time_zone = fields.required("timeZone", wire::time_zone);
        Some(Self {
            name: name?,
            currency: currency?,
            time_zone: time_zone?,
        })
    }
}

#[derive(FromRow, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Organisation {
    #[sqlx(flatten)]
    #[serde(flatten)]
    pub versioned: Versioned,
    pub name: String,
    pub currency: String,
    pub time_zone: String,
}

impl Organisation {
    pub fn activity_values(&self) -> serde_json::Value {
        json!({"name": self.name, "currency": self.currency, "timeZone": self.time_zone})
    }
}

async fn find(conn: &mut PgConnection, id: i64) -> Result<Organisation> {
    sqlx::query_as("SELECT id, name, currency, time_zone, version, created_at, updated_at FROM organisations WHERE id = $1")
        .bind(id).fetch_optional(conn).await?.ok_or_else(|| Kind::NotFound.into())
}

pub async fn get(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Organisation>> {
    let mut tx = db::read_snapshot(&state.db).await?;
    let access = Access::from_path(&mut tx, &actor, &uri).await?;
    wire::no_query(&uri)?;
    let organisation = find(&mut tx, access.organisation_id).await?;
    tx.commit().await?;
    Ok(Json(organisation))
}

pub async fn update(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Json<Organisation>> {
    let organisation_id = {
        let mut conn = state.db.acquire().await?;
        let access = Access::from_path(&mut conn, &actor, request.uri()).await?;
        access.require("update_organisation")?;
        access.organisation_id
    };
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    fields.require_change(&["name", "timeZone"]);
    let version = fields.required("version", wire::version);
    let name = fields.optional("name", |value| wire::name(value, 120));
    let time_zone = fields.optional("timeZone", wire::time_zone);
    fields.finish()?;

    let mut tx = state.db.begin().await?;
    db::lock_organisation(&mut tx, organisation_id).await?;
    let access = Access::resolve(&mut tx, &actor, organisation_id).await?;
    access.require("update_organisation")?;
    let mut organisation = find(&mut tx, organisation_id).await?;
    organisation
        .versioned
        .check(version.expect("validated version"))?;

    let name = name.as_deref().unwrap_or(&organisation.name);
    let time_zone = time_zone.as_deref().unwrap_or(&organisation.time_zone);
    let mut changes = Changes::default();
    changes.field("name", organisation.name.as_str(), name);
    changes.field("timeZone", organisation.time_zone.as_str(), time_zone);
    if let Some(change) = changes.into_change("updated") {
        let activity = access.activity();
        organisation = sqlx::query_as(
            "UPDATE organisations SET name = $2, time_zone = $3, updated_at = $4, version = version + 1
             WHERE id = $1 RETURNING id, name, currency, time_zone, version, created_at, updated_at",
        ).bind(organisation_id).bind(name).bind(time_zone).bind(activity.at).fetch_one(&mut *tx).await?;
        activity
            .record(&mut tx, "organisation", organisation_id, change)
            .await?;
    }
    tx.commit().await?;
    Ok(Json(organisation))
}
