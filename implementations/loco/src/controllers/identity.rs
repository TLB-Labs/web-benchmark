use axum::{
    Json,
    extract::{Request, State},
    http::{StatusCode, Uri},
    routing::{get, post},
};
use loco_rs::{app::AppContext, controller::Routes};
use sea_orm::{
    ActiveModelTrait, ColumnTrait, DatabaseTransaction, EntityTrait, QueryFilter, QueryOrder, Set,
    TransactionTrait,
};
use serde_json::{Value, json};

use crate::{
    activity::Activity,
    auth::{self, Passwords, SignedIn},
    directory,
    models::{membership, organisation, user, work_order_counter},
    problem::{Kind, Problem, Result},
    repository::{self, Instant},
    responses,
    wire::{self, Fields, PERMISSIONS},
};

const STARTERS: [(&str, &[&str]); 4] = [
    ("Administrator", PERMISSIONS),
    (
        "Manager",
        &[
            "manage_customers",
            "manage_projects",
            "see_all_work",
            "manage_work_orders",
            "approve_work_orders",
            "sign_off_work_orders",
            "own_work_orders",
            "be_assigned_tasks",
            "contribute",
            "see_activity_log",
            "see_reports",
        ],
    ),
    ("Technician", &["be_assigned_tasks", "contribute"]),
    ("Viewer", &["see_all_work", "see_reports"]),
];

pub fn routes() -> Routes {
    Routes::new()
        .add("/register", post(register))
        .add("/session", post(sign_in).delete(sign_out))
        .add("/me", get(me))
        .add("/me/memberships", get(super::memberships::mine))
}

async fn sign_in(State(ctx): State<AppContext>, request: Request) -> Result<Json<Value>> {
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    let email = fields.required("email", wire::email);
    let password = fields.required("password", wire::password);
    fields.finish()?;
    let user = repository::user_by_email(&ctx.db, &email.expect("validated email")).await?;
    let hash = user.as_ref().map_or_else(
        || auth::DUMMY_HASH.to_owned(),
        |user| user.password_hash.clone(),
    );
    let verified = Passwords::from_context(&ctx)?
        .verify(password.expect("validated password"), hash)
        .await?;
    let user = user.filter(|_| verified).ok_or(Kind::InvalidCredentials)?;
    let (value, expires) = auth::issue(&ctx.db, user.id).await?;
    Ok(Json(
        json!({"accessToken": value, "tokenType": "Bearer", "expiresAt": responses::instant(expires)}),
    ))
}

async fn sign_out(State(ctx): State<AppContext>, actor: SignedIn, uri: Uri) -> Result<StatusCode> {
    wire::no_query(&uri)?;
    auth::revoke(&ctx.db, actor).await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn me(State(ctx): State<AppContext>, actor: SignedIn, uri: Uri) -> Result<Json<Value>> {
    wire::no_query(&uri)?;
    let user = user::Entity::find_by_id(actor.user_id)
        .one(&ctx.db)
        .await?
        .ok_or(Kind::Unauthenticated)?;
    Ok(Json(responses::user(&user)))
}

struct OrganisationSettings {
    name: String,
    currency: String,
    time_zone: String,
}

async fn register(
    State(ctx): State<AppContext>,
    request: Request,
) -> Result<(StatusCode, Json<Value>)> {
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    let name = fields.required("name", |value| wire::name(value, 120));
    let email = fields.required("email", wire::email);
    let password = fields.required("password", wire::password);
    let settings = fields.object("organisation").and_then(|mut settings| {
        let name = settings.required("name", |value| wire::name(value, 120));
        let currency = settings.required("currency", |value| {
            wire::choice(value, &["EUR", "GBP", "JPY", "KWD", "USD"])
        });
        let time_zone = settings.required("timeZone", wire::time_zone);
        fields.include(settings);
        Some(OrganisationSettings {
            name: name?,
            currency: currency?,
            time_zone: time_zone?,
        })
    });
    fields.finish()?;
    let email = email.expect("validated email");
    let password_hash = Passwords::from_context(&ctx)?
        .hash(password.expect("validated password"))
        .await?;

    let tx = ctx.db.begin().await?;
    repository::lock_email(&tx, &email).await?;
    if repository::user_by_email(&tx, &email).await?.is_some() {
        return Err(Kind::DuplicateEmail.into());
    }
    let invitations =
        repository::invitations(&email).order_by_asc(membership::Column::OrganisationId);
    let pending = invitations.clone().all(&tx).await?;
    match (pending.is_empty(), &settings) {
        (true, None) => return Err(Problem::body_field("/organisation", "required")),
        (false, Some(_)) => {
            return Err(Problem::body_field("/organisation", "invalid_combination"));
        }
        _ => {}
    }

    // Membership creation takes these locks in the same order. Refresh the
    // invitations under the locks so concurrent role changes are preserved.
    for invitation in &pending {
        repository::lock_organisation(&tx, invitation.organisation_id).await?;
    }
    let at = repository::command_time();
    let user = user::ActiveModel {
        name: Set(name.expect("validated name")),
        email: Set(email),
        password_hash: Set(password_hash),
        created_at: Set(at),
        updated_at: Set(at),
        ..Default::default()
    }
    .insert(&tx)
    .await
    .map_err(|err| Problem::unique_violation(err, "users_email_key", Kind::DuplicateEmail))?;
    if let Some(settings) = settings {
        found_organisation(&tx, &user, settings, at).await?;
    } else {
        for invitation in invitations.all(&tx).await? {
            activate(&tx, &user, invitation, at).await?;
        }
    }
    tx.commit().await?;
    Ok((
        StatusCode::CREATED,
        Json(json!({"user": responses::user(&user)})),
    ))
}

async fn found_organisation(
    tx: &DatabaseTransaction,
    user: &user::Model,
    settings: OrganisationSettings,
    at: Instant,
) -> Result<()> {
    let organisation = organisation::ActiveModel {
        name: Set(settings.name),
        currency: Set(settings.currency),
        time_zone: Set(settings.time_zone),
        version: Set(1),
        created_at: Set(at),
        updated_at: Set(at),
        ..Default::default()
    }
    .insert(tx)
    .await?;
    work_order_counter::ActiveModel {
        organisation_id: Set(organisation.id),
        last_number: Set(0),
        created_at: Set(at),
        updated_at: Set(at),
        ..Default::default()
    }
    .insert(tx)
    .await?;

    let mut roles = Vec::with_capacity(STARTERS.len());
    for (name, grants) in STARTERS {
        let grants = grants
            .iter()
            .map(|grant| (*grant).to_owned())
            .collect::<Vec<_>>();
        let role = directory::insert_role(
            tx,
            organisation.id,
            name.to_owned(),
            name == "Administrator",
            &grants,
            at,
        )
        .await?;
        roles.push((role, grants));
    }
    let admin =
        directory::insert_membership(tx, &roles[0].0, Some(user.id), &user.email, at).await?;
    let activity = Activity {
        db: tx,
        organisation_id: organisation.id,
        actor_id: admin.id,
        at,
    };
    activity
        .created(
            "organisation",
            organisation.id,
            responses::organisation_values(&organisation),
        )
        .await?;
    for (role, grants) in roles {
        activity
            .created("role", role.id, responses::role_values(&role, &grants))
            .await?;
    }
    activity
        .created(
            "membership",
            admin.id,
            responses::membership_values(&admin, Some(user)),
        )
        .await
}

async fn activate(
    tx: &DatabaseTransaction,
    user: &user::Model,
    invitation: membership::Model,
    at: Instant,
) -> Result<()> {
    let role = directory::role(tx, invitation.organisation_id, invitation.role_id).await?;
    let before = responses::membership_values(&invitation, None);
    let version = invitation.version;
    let mut edit: membership::ActiveModel = invitation.into();
    edit.user_id = Set(Some(user.id));
    edit.invited_email = Set(None);
    edit.state = Set("active".into());
    edit.version = Set(version + 1);
    edit.updated_at = Set(at);
    let active = membership::Entity::update(edit)
        .validate()?
        .filter(membership::Column::OrganisationId.eq(role.organisation_id))
        .exec(tx)
        .await?;
    directory::mark_held(tx, &role).await?;
    Activity {
        db: tx,
        organisation_id: active.organisation_id,
        actor_id: active.id,
        at,
    }
    .changed(
        "membership",
        active.id,
        "activated",
        before,
        responses::membership_values(&active, Some(user)),
    )
    .await
}
