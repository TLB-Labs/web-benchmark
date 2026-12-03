use axum::{
    Json,
    extract::{Request, State},
    http::{StatusCode, Uri},
    response::{IntoResponse, Response},
};
use chrono::{DateTime, Utc};
use serde::Serialize;
use serde_json::{Value, json};
use sqlx::{FromRow, PgConnection};

use super::{Access, roles};
use crate::{
    AppState,
    auth::{self, SignedIn},
    db::{self, Change, Changes, Reference, Versioned},
    problem::{Kind, Problem, Result},
    wire::{self, Fields, PageQuery},
};

// Keep the role and user projection identical for the directory, the current
// user's memberships and command responses.
macro_rules! membership_select {
    ($extra:literal, $join:literal, $condition:literal) => {
        concat!(
            r#"SELECT m.id, m.user_id, m.role_id, m.state, m.version, m.created_at, m.updated_at,
                      r.name AS role_name, u.name, lower(btrim(coalesce(u.email, m.invited_email)) COLLATE "C") AS email "#,
            $extra,
            " FROM memberships m
              JOIN roles r ON r.organisation_id = m.organisation_id AND r.id = m.role_id
              LEFT JOIN users u ON u.id = m.user_id ",
            $join,
            " WHERE ", $condition,
        )
    };
}

#[derive(FromRow)]
pub struct Membership {
    #[sqlx(flatten)]
    pub versioned: Versioned,
    pub role_id: i64,
    user_id: Option<i64>,
    name: Option<String>,
    email: String,
    role_name: String,
    state: String,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct MembershipView<'a> {
    #[serde(flatten)]
    versioned: &'a Versioned,
    user_id: Option<String>,
    name: Option<&'a str>,
    role: Reference<'a>,
    state: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    email: Option<&'a str>,
}

impl Membership {
    fn view(&self, show_email: bool) -> MembershipView<'_> {
        MembershipView {
            versioned: &self.versioned,
            user_id: self.user_id.map(|id| id.to_string()),
            name: self.name.as_deref(),
            role: Reference {
                id: self.role_id,
                name: &self.role_name,
            },
            state: &self.state,
            email: show_email.then_some(&self.email),
        }
    }

    pub fn activity_values(&self) -> Value {
        json!({
            "userId": self.user_id.map(|id| id.to_string()),
            "name": self.name,
            "email": self.email,
            "roleId": self.role_id.to_string(),
            "state": self.state,
        })
    }
}

#[derive(FromRow)]
struct MyMembership {
    #[sqlx(flatten)]
    membership: Membership,
    organisation_id: i64,
    organisation_name: String,
    permissions: Vec<String>,
}

#[derive(Serialize)]
struct MyMembershipView<'a> {
    #[serde(flatten)]
    membership: MembershipView<'a>,
    organisation: Reference<'a>,
    permissions: &'a [String],
}

pub async fn list_mine(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Response> {
    let page = PageQuery::read(&uri, true)?;
    let mut tx = db::read_snapshot(&state.db).await?;
    let total = sqlx::query_scalar(
        "SELECT count(*) FROM memberships WHERE user_id = $1 AND ($2::text IS NULL OR state = $2)",
    )
    .bind(actor.user_id)
    .bind(&page.state)
    .fetch_one(&mut *tx)
    .await?;
    let rows: Vec<MyMembership> = sqlx::query_as(membership_select!(
        ", m.organisation_id, o.name AS organisation_name,
         ARRAY(SELECT p.name FROM role_permissions rp JOIN permissions p ON p.id = rp.permission_id
               WHERE rp.organisation_id = m.organisation_id AND rp.role_id = m.role_id
               ORDER BY p.id) AS permissions",
        "JOIN organisations o ON o.id = m.organisation_id",
        r#"m.user_id = $1 AND ($2::text IS NULL OR m.state = $2)
           ORDER BY m.created_at DESC, m.id::text COLLATE "C" OFFSET $3 LIMIT $4"#
    ))
    .bind(actor.user_id)
    .bind(&page.state)
    .bind(page.offset)
    .bind(page.limit)
    .fetch_all(&mut *tx)
    .await?;
    tx.commit().await?;
    let items = rows
        .iter()
        .map(|row| MyMembershipView {
            membership: row.membership.view(false),
            organisation: Reference {
                id: row.organisation_id,
                name: &row.organisation_name,
            },
            permissions: &row.permissions,
        })
        .collect();
    Ok(Json(page.page(items, total)).into_response())
}

pub async fn list(State(state): State<AppState>, actor: SignedIn, uri: Uri) -> Result<Response> {
    let mut tx = db::read_snapshot(&state.db).await?;
    let access = Access::from_path(&mut tx, &actor, &uri).await?;
    let page = PageQuery::read(&uri, true)?;
    let total = sqlx::query_scalar(
        "SELECT count(*) FROM memberships WHERE organisation_id = $1 AND ($2::text IS NULL OR state = $2)",
    ).bind(access.organisation_id).bind(&page.state).fetch_one(&mut *tx).await?;
    let rows: Vec<Membership> = sqlx::query_as(membership_select!(
        "",
        "",
        r#"m.organisation_id = $1 AND ($2::text IS NULL OR m.state = $2)
           ORDER BY m.created_at DESC, m.id::text COLLATE "C" OFFSET $3 LIMIT $4"#
    ))
    .bind(access.organisation_id)
    .bind(&page.state)
    .bind(page.offset)
    .bind(page.limit)
    .fetch_all(&mut *tx)
    .await?;
    tx.commit().await?;
    let show_email = access.grants("manage_memberships");
    let items = rows.iter().map(|row| row.view(show_email)).collect();
    Ok(Json(page.page(items, total)).into_response())
}

async fn find(conn: &mut PgConnection, org: i64, id: i64) -> Result<Membership> {
    sqlx::query_as(membership_select!(
        "",
        "",
        "m.organisation_id = $1 AND m.id = $2"
    ))
    .bind(org)
    .bind(id)
    .fetch_optional(conn)
    .await?
    .ok_or_else(|| Kind::NotFound.into())
}

pub async fn insert(
    conn: &mut PgConnection,
    org: i64,
    role_id: i64,
    user_id: Option<i64>,
    email: &str,
    at: DateTime<Utc>,
) -> Result<Membership> {
    let (invited_email, state) = match user_id {
        Some(_) => (None, "active"),
        None => (Some(email), "invited"),
    };
    let id = sqlx::query_scalar(
        "INSERT INTO memberships (organisation_id, role_id, user_id, invited_email, state, created_at, updated_at)
         VALUES ($1, $2, $3, $4, $5, $6, $6) RETURNING id",
    ).bind(org).bind(role_id).bind(user_id).bind(invited_email).bind(state).bind(at)
        .fetch_one(&mut *conn).await.map_err(|error| -> Problem {
            match error.as_database_error().and_then(|e| e.constraint()) {
                Some("memberships_pending_email_key" | "memberships_user_id_organisation_id_key") => Kind::DuplicateMembership.into(),
                _ => error.into(),
            }
        })?;
    roles::hold(conn, org, role_id).await?;
    find(conn, org, id).await
}

pub async fn create(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let org = {
        let mut conn = state.db.acquire().await?;
        let access = Access::from_path(&mut conn, &actor, request.uri()).await?;
        access.require("manage_memberships")?;
        access.organisation_id
    };
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    let email = fields.required("email", wire::email);
    let role_id = fields.required("roleId", wire::record_id);
    fields.finish()?;
    let email = email.expect("validated email");
    let role_id = role_id.expect("validated role ID");

    let mut tx = state.db.begin().await?;
    db::lock_email(&mut tx, &email).await?;
    db::lock_organisation(&mut tx, org).await?;
    let access = Access::resolve(&mut tx, &actor, org).await?;
    access.require("manage_memberships")?;
    let role = roles::find(&mut tx, org, role_id).await?;
    access.can_delegate(&role.permissions)?;

    let user_id = auth::user_by_email(&mut tx, &email)
        .await?
        .map(|user| user.record.id);
    let exists: bool = sqlx::query_scalar(
        r#"SELECT EXISTS (SELECT 1 FROM memberships WHERE organisation_id = $1 AND
              (user_id = $2 OR (state = 'invited' AND lower(btrim(invited_email) COLLATE "C") = $3)))"#,
    ).bind(org).bind(user_id).bind(&email).fetch_one(&mut *tx).await?;
    if exists {
        return Err(Kind::DuplicateMembership.into());
    }
    let activity = access.activity();
    let membership = insert(&mut tx, org, role_id, user_id, &email, activity.at).await?;
    let id = membership.versioned.record.id;
    activity
        .record(
            &mut tx,
            "membership",
            id,
            Change::Created(membership.activity_values()),
        )
        .await?;
    tx.commit().await?;
    Ok(db::created(
        format!("/organisations/{org}/memberships/{id}"),
        membership.view(true),
    ))
}

async fn authorised_target(
    conn: &mut PgConnection,
    access: &Access,
    id: i64,
) -> Result<(Membership, roles::Role)> {
    let membership = find(conn, access.organisation_id, id).await?;
    access.require("manage_memberships")?;
    let role = roles::find(conn, access.organisation_id, membership.role_id).await?;
    access.can_delegate(&role.permissions)?;
    Ok((membership, role))
}

async fn has_unfinished_work(conn: &mut PgConnection, org: i64, id: i64) -> Result<bool> {
    Ok(sqlx::query_scalar(
        "SELECT EXISTS (SELECT 1 FROM tasks WHERE organisation_id = $1 AND assignee_membership_id = $2
                        AND state IN ('to_do', 'in_progress', 'blocked'))
             OR EXISTS (SELECT 1 FROM work_orders WHERE organisation_id = $1 AND owner_membership_id = $2
                        AND state NOT IN ('closed', 'cancelled'))",
    ).bind(org).bind(id).fetch_one(conn).await?)
}

async fn has_another_administrator(
    conn: &mut PgConnection,
    org: i64,
    id: i64,
    role_id: i64,
) -> Result<bool> {
    Ok(sqlx::query_scalar(
        "SELECT EXISTS (SELECT 1 FROM memberships WHERE organisation_id = $1 AND id <> $2
                        AND role_id = $3 AND state = 'active')",
    )
    .bind(org)
    .bind(id)
    .bind(role_id)
    .fetch_one(conn)
    .await?)
}

pub async fn update(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let (org, id) = {
        let mut tx = db::read_snapshot(&state.db).await?;
        let access = Access::from_path(&mut tx, &actor, request.uri()).await?;
        let id = wire::path_id(request.uri(), 4, "membershipId")?;
        authorised_target(&mut tx, &access, id).await?;
        tx.commit().await?;
        (access.organisation_id, id)
    };
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    fields.require_change(&["roleId", "state"]);
    let version = fields.required("version", wire::version);
    let role_id = fields.optional("roleId", wire::record_id);
    let state_change = fields.optional("state", |value| {
        wire::choice(value, &["active", "suspended"])
    });
    fields.finish()?;

    let mut tx = state.db.begin().await?;
    db::lock_organisation(&mut tx, org).await?;
    let access = Access::resolve(&mut tx, &actor, org).await?;
    // Use the membership row lock also used by assignment and ownership commands.
    sqlx::query_scalar::<_, i64>(
        "SELECT id FROM memberships WHERE organisation_id = $1 AND id = $2 FOR UPDATE",
    )
    .bind(org)
    .bind(id)
    .fetch_optional(&mut *tx)
    .await?
    .ok_or(Kind::NotFound)?;
    let (mut target, current_role) = authorised_target(&mut tx, &access, id).await?;
    let proposed_role = match role_id {
        Some(role_id) if role_id != target.role_id => {
            Some(roles::find(&mut tx, org, role_id).await?)
        }
        _ => None,
    };
    let role = proposed_role.as_ref().unwrap_or(&current_role);
    access.can_delegate(&role.permissions)?;
    target
        .versioned
        .check(version.expect("validated version"))?;

    let membership_state = state_change.as_deref().unwrap_or(&target.state);
    if (target.state == "invited" && state_change.is_some())
        || (target.state == "active"
            && membership_state == "suspended"
            && has_unfinished_work(&mut tx, org, id).await?)
    {
        return Err(Kind::LifecycleConflict.into());
    }
    if target.state == "active"
        && current_role.is_administrator
        && (membership_state != "active" || !role.is_administrator)
        && !has_another_administrator(&mut tx, org, id, target.role_id).await?
    {
        return Err(Kind::LastAdministrator.into());
    }

    let role_id = role.versioned.record.id;
    let mut changes = Changes::default();
    changes.field("roleId", target.role_id.to_string(), role_id.to_string());
    changes.field("state", target.state.as_str(), membership_state);
    let action = match (target.state.as_str(), membership_state) {
        ("active", "suspended") => "suspended",
        ("suspended", "active") => "resumed",
        _ => "updated",
    };
    if let Some(change) = changes.into_change(action) {
        let activity = access.activity();
        sqlx::query(
            "UPDATE memberships SET role_id = $3, state = $4, updated_at = $5, version = version + 1
             WHERE organisation_id = $1 AND id = $2",
        ).bind(org).bind(id).bind(role_id).bind(membership_state).bind(activity.at).execute(&mut *tx).await?;
        if target.role_id != role_id {
            roles::hold(&mut tx, org, role_id).await?;
        }
        activity.record(&mut tx, "membership", id, change).await?;
        target = find(&mut tx, org, id).await?;
    }

    let self_edit = access.id == id;
    let visible = !self_edit || target.state == "active";
    let show_email = if self_edit {
        role.permissions
            .iter()
            .any(|permission| permission == "manage_memberships")
    } else {
        access.grants("manage_memberships")
    };
    tx.commit().await?;
    if !visible {
        return Ok(StatusCode::NO_CONTENT.into_response());
    }
    Ok(Json(target.view(show_email)).into_response())
}
