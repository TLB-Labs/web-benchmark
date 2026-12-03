use axum::{
    Json,
    extract::{Request, State},
    http::StatusCode,
};
use chrono::{DateTime, Utc};
use serde::Serialize;
use sqlx::{FromRow, PgConnection};

use crate::{
    AppState,
    auth::{self, User},
    db::{self, Activity, Change, Changes},
    directory::{
        memberships,
        organisations::{Organisation, Settings},
        roles,
    },
    problem::{Kind, Problem, Result},
    wire::{self, Fields, PERMISSIONS},
};

const STARTING_ROLES: [(&str, &[&str]); 4] = [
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

#[derive(FromRow)]
struct Invitation {
    id: i64,
    organisation_id: i64,
    role_id: i64,
}

#[derive(Serialize)]
pub struct Registration {
    user: User,
}

pub async fn register(
    State(state): State<AppState>,
    request: Request,
) -> Result<(StatusCode, Json<Registration>)> {
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    let name = fields.required("name", |value| wire::name(value, 120));
    let email = fields.required("email", wire::email);
    let password = fields.required("password", wire::password);
    let settings = fields.object("organisation").and_then(|mut child| {
        let settings = Settings::read(&mut child);
        fields.include(child);
        settings
    });
    fields.finish()?;
    let email = email.expect("validated email");

    // Normalisation and CPU-bound hashing precede the database transaction.
    // The transaction then serialises the email's user and invitation decisions.
    let hash = state
        .passwords
        .hash(password.expect("validated password"))
        .await?;
    let mut tx = state.db.begin().await?;
    db::lock_email(&mut tx, &email).await?;
    if auth::user_by_email(&mut tx, &email).await?.is_some() {
        return Err(Kind::DuplicateEmail.into());
    }
    let organisations: Vec<i64> = sqlx::query_scalar(
        r#"SELECT organisation_id FROM memberships
           WHERE state = 'invited' AND lower(btrim(invited_email) COLLATE "C") = $1
           ORDER BY organisation_id"#,
    )
    .bind(&email)
    .fetch_all(&mut *tx)
    .await?;
    match (organisations.is_empty(), &settings) {
        (true, None) => return Err(Problem::body_field("/organisation", "required")),
        (false, Some(_)) => {
            return Err(Problem::body_field("/organisation", "invalid_combination"));
        }
        _ => {}
    }
    // Always lock the email first and then organisations in numeric ID order.
    for organisation_id in organisations {
        db::lock_organisation(&mut tx, organisation_id).await?;
    }

    let at = Utc::now();
    let user = sqlx::query_as(
        "INSERT INTO users (name, email, password_hash, created_at, updated_at)
         VALUES ($1, $2, $3, $4, $4) RETURNING id, name, email, created_at, updated_at",
    )
    .bind(name.expect("validated name"))
    .bind(&email)
    .bind(hash)
    .bind(at)
    .fetch_one(&mut *tx)
    .await
    .map_err(|error| Problem::unique_violation(error, "users_email_key", Kind::DuplicateEmail))?;
    if let Some(settings) = settings {
        found_organisation(&mut tx, &user, settings, at).await?;
    } else {
        activate_invitations(&mut tx, &user, at).await?;
    }
    tx.commit().await?;
    Ok((StatusCode::CREATED, Json(Registration { user })))
}

async fn found_organisation(
    conn: &mut PgConnection,
    user: &User,
    settings: Settings,
    at: DateTime<Utc>,
) -> Result<()> {
    let organisation: Organisation = sqlx::query_as(
        "INSERT INTO organisations (name, currency, time_zone, created_at, updated_at)
         VALUES ($1, $2, $3, $4, $4) RETURNING id, name, currency, time_zone, version, created_at, updated_at",
    ).bind(settings.name).bind(settings.currency).bind(settings.time_zone).bind(at)
        .fetch_one(&mut *conn).await?;
    let org = organisation.versioned.record.id;
    sqlx::query("INSERT INTO work_order_counters (organisation_id, created_at, updated_at) VALUES ($1, $2, $2)")
        .bind(org).bind(at).execute(&mut *conn).await?;
    let mut starting_roles = Vec::with_capacity(STARTING_ROLES.len());
    for (name, grants) in STARTING_ROLES {
        let grants = grants
            .iter()
            .map(|permission| (*permission).to_owned())
            .collect::<Vec<_>>();
        let role = roles::insert(conn, org, name, &grants, name == "Administrator", at).await?;
        starting_roles.push(role);
    }
    let admin = memberships::insert(
        conn,
        org,
        starting_roles[0].versioned.record.id,
        Some(user.record.id),
        &user.email,
        at,
    )
    .await?;
    let membership_id = admin.versioned.record.id;
    let activity = Activity {
        organisation_id: org,
        actor_id: membership_id,
        at,
    };
    activity
        .record(
            conn,
            "organisation",
            org,
            Change::Created(organisation.activity_values()),
        )
        .await?;
    for role in starting_roles {
        activity
            .record(
                conn,
                "role",
                role.versioned.record.id,
                Change::Created(
                    serde_json::json!({"name": role.name, "permissions": role.permissions}),
                ),
            )
            .await?;
    }
    activity
        .record(
            conn,
            "membership",
            membership_id,
            Change::Created(admin.activity_values()),
        )
        .await?;
    Ok(())
}

async fn activate_invitations(
    conn: &mut PgConnection,
    user: &User,
    at: DateTime<Utc>,
) -> Result<()> {
    let invitations: Vec<Invitation> = sqlx::query_as(
        r#"UPDATE memberships SET user_id = $2, invited_email = NULL, state = 'active',
                   updated_at = $3, version = version + 1
           WHERE state = 'invited' AND lower(btrim(invited_email) COLLATE "C") = $1
           RETURNING id, organisation_id, role_id"#,
    )
    .bind(&user.email)
    .bind(user.record.id)
    .bind(at)
    .fetch_all(&mut *conn)
    .await?;

    for invitation in invitations {
        roles::hold(conn, invitation.organisation_id, invitation.role_id).await?;
        let mut changes = Changes::default();
        changes.field("userId", None, Some(user.record.id.to_string()));
        changes.field("name", None, Some(user.name.as_str()));
        changes.field("state", "invited", "active");
        let activity = Activity {
            organisation_id: invitation.organisation_id,
            actor_id: invitation.id,
            at,
        };
        activity
            .record(
                conn,
                "membership",
                invitation.id,
                changes
                    .into_change("activated")
                    .expect("invitation state changes"),
            )
            .await?;
    }
    Ok(())
}
