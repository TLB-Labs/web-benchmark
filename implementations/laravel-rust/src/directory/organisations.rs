use laravel::auth::{Authenticated, Authorizable};
use laravel::axum::extract::Request;
use laravel::http::Response;
use laravel::model::update;
use laravel::{Result, db};
use serde_json::{Value, json};

use crate::clock::{command_time, instant};
use crate::directory::{
    Changes, DirectoryPolicy, Member, lock_organisation, read_snapshot, record,
};
use crate::models::{Organisation, User};
use crate::problem::{Problem, json_response};
use crate::wire::{self, OrganisationPatch};

fn representation(organisation: &Organisation) -> Value {
    json!({
        "id": organisation.id.to_string(), "name": organisation.name, "currency": organisation.currency,
        "timeZone": organisation.time_zone, "version": organisation.version,
        "createdAt": instant(organisation.created_at), "updatedAt": instant(organisation.updated_at)
    })
}

pub async fn show(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    let uri = request.into_parts().0.uri;
    let id = wire::path_id(&uri, 2, "organisationId")?;
    db::transaction(async |_| {
        read_snapshot().await?;
        Member::active(&user, id).await?;
        wire::no_query(&uri)?;
        let organisation = Organisation::find(id).await?.ok_or(Problem::NotFound)?;
        Ok(json_response(200, representation(&organisation)))
    })
    .await
}

pub async fn patch(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    let id = wire::path_id(request.uri(), 2, "organisationId")?;
    Member::active(&user, id)
        .await?
        .authorize(DirectoryPolicy::update_organisation, ())
        .await?;
    wire::no_query(request.uri())?;
    let input = OrganisationPatch::read(request).await?;
    db::transaction(async |_| {
        let mut organisation = lock_organisation(id).await?;
        let actor = Member::active(&user, id).await?;
        actor
            .authorize(DirectoryPolicy::update_organisation, ())
            .await?;
        Problem::StaleVersion.require(organisation.version == input.version)?;

        let name = input.name.as_deref().unwrap_or(&organisation.name);
        let time_zone = input
            .time_zone
            .as_deref()
            .unwrap_or(&organisation.time_zone);
        let mut changes = Changes::default();
        changes.field("name", &organisation.name, name);
        changes.field("timeZone", &organisation.time_zone, time_zone);
        if changes.changed() {
            let now = command_time();
            update!(organisation {
                name: name.to_owned(),
                time_zone: time_zone.to_owned(),
                version: organisation.version + 1,
                updated_at: now
            })
            .await?;
            record(
                &actor.membership,
                "updated",
                "organisation",
                id,
                now,
                changes.values(),
            )
            .await?;
        }
        Ok(json_response(200, representation(&organisation)))
    })
    .await
}
