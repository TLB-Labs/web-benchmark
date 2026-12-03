use laravel::axum::extract::Request;
use laravel::http::Response;
use laravel::model::update;
use laravel::time::Timestamp;
use laravel::{Result, db, hash};
use serde_json::json;

use crate::clock::command_time;
use crate::directory::{
    Changes, PERMISSIONS, lock_email, lock_organisation, mark_role_held, record, replace_grants,
    scoped_role, user_json,
};
use crate::models::{Membership, Organisation, Role, User};
use crate::problem::{Problem, json_response};
use crate::wire::{self, OrganisationSettings, Registration};

pub async fn register(request: Request) -> Result<Response> {
    wire::no_query(request.uri())?;
    let input = Registration::read(request).await?;
    let email = &input.credentials.email;
    let user = db::transaction(async |_| {
        lock_email(email).await?;
        Problem::DuplicateEmail.require(User::by_email(email).await?.is_none())?;
        let invitations =
            Membership::invitations(email).order_by(Membership::organisation_id.asc());
        let organisations: Vec<i64> = invitations.pluck(Membership::organisation_id).await?;
        match (organisations.is_empty(), input.organisation.is_some()) {
            (true, false) => {
                return Err(Problem::Validation.field("body", "/organisation", "required"));
            }
            (false, true) => {
                return Err(Problem::Validation.field(
                    "body",
                    "/organisation",
                    "invalid_combination",
                ));
            }
            _ => {}
        }

        let password_hash = hash::make(&input.credentials.password).await?;
        // Match the lock order of membership commands, even across several organisations.
        for id in organisations {
            lock_organisation(id).await?;
        }
        let now = command_time();
        let user = User::create()
            .name(&input.name)
            .email(email)
            .password_hash(password_hash)
            .created_at(now)
            .updated_at(now)
            .await?;
        if let Some(settings) = &input.organisation {
            establish_organisation(settings, &user, now).await?;
        } else {
            for mut invitation in invitations.lock_for_update().get().await? {
                let role = scoped_role(invitation.organisation_id, invitation.role_id).await?;
                mark_role_held(&role).await?;
                update!(invitation {
                    user_id: Some(user.id),
                    invited_email: None::<String>,
                    state: "active",
                    updated_at: now,
                    version: invitation.version + 1,
                })
                .await?;
                let mut changes = Changes::default();
                changes.field("userId", None::<String>, user.id.to_string());
                changes.field("name", None::<String>, &user.name);
                changes.field("state", "invited", "active");
                record(
                    &invitation,
                    "activated",
                    "membership",
                    invitation.id,
                    now,
                    changes.values(),
                )
                .await?;
            }
        }
        Ok(user)
    })
    .await?;
    Ok(json_response(201, json!({ "user": user_json(&user) })))
}

async fn establish_organisation(
    settings: &OrganisationSettings,
    user: &User,
    now: Timestamp,
) -> Result<()> {
    let organisation = Organisation::create()
        .name(&settings.name)
        .currency(&settings.currency)
        .time_zone(&settings.time_zone)
        .created_at(now)
        .updated_at(now)
        .await?;
    let organisation_id = organisation.id;
    db::query!(
        "INSERT INTO work_order_counters (organisation_id, created_at, updated_at)
                VALUES ({organisation_id}, {now}, {now})"
    )
    .insert()
    .await?;
    let starting_grants: [(&str, &[&str]); 4] = [
        ("Administrator", &PERMISSIONS),
        ("Manager", &PERMISSIONS[3..]),
        ("Technician", &["be_assigned_tasks", "contribute"]),
        ("Viewer", &["see_all_work", "see_reports"]),
    ];
    let mut roles = Vec::with_capacity(starting_grants.len());
    for (name, permissions) in starting_grants {
        let is_administrator = name == "Administrator";
        let role = Role::create()
            .organisation_id(organisation_id)
            .name(name)
            .is_administrator(is_administrator)
            .ever_held(is_administrator)
            .created_at(now)
            .updated_at(now)
            .await?;
        let permissions: Vec<String> = permissions.iter().map(|name| (*name).to_owned()).collect();
        replace_grants(&role, &[], &permissions, now).await?;
        roles.push((role, permissions));
    }
    let role_id = roles[0].0.id;
    let actor = Membership::create()
        .organisation_id(organisation_id)
        .user_id(Some(user.id))
        .role_id(role_id)
        .state("active")
        .created_at(now)
        .updated_at(now)
        .await?;
    let organisation_values = json!({ "name": settings.name, "currency": settings.currency, "timeZone": settings.time_zone });
    record(
        &actor,
        "created",
        "organisation",
        organisation_id,
        now,
        (None, Some(organisation_values)),
    )
    .await?;
    for (role, permissions) in roles {
        let values = json!({ "name": role.name, "permissions": permissions });
        record(
            &actor,
            "created",
            "role",
            role.id,
            now,
            (None, Some(values)),
        )
        .await?;
    }
    let values = json!({
        "userId": user.id.to_string(), "name": user.name, "email": user.email, "roleId": role_id.to_string(), "state": "active"
    });
    record(
        &actor,
        "created",
        "membership",
        actor.id,
        now,
        (None, Some(values)),
    )
    .await
}
