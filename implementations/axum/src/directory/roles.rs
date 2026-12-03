use axum::{
    Json,
    extract::{Request, State},
    http::{StatusCode, Uri},
    response::Response,
};
use chrono::{DateTime, Utc};
use serde::Serialize;
use serde_json::json;
use sqlx::{FromRow, PgConnection};

use super::Access;
use crate::{
    AppState,
    auth::SignedIn,
    db::{self, Change, Changes, Versioned},
    problem::{Kind, Problem, Result},
    wire::{self, Fields, Page, PageQuery},
};

macro_rules! role_select {
    ($tail:literal) => {
        concat!(
            "SELECT r.id, r.name, r.is_administrator, r.ever_held, r.version, r.created_at, r.updated_at,
                    ARRAY(SELECT p.name FROM role_permissions rp JOIN permissions p ON p.id = rp.permission_id
                          WHERE rp.organisation_id = r.organisation_id AND rp.role_id = r.id
                          ORDER BY p.id) AS permissions
             FROM roles r WHERE r.organisation_id = $1 ",
            $tail,
        )
    };
}

#[derive(FromRow, Serialize)]
pub struct Role {
    #[sqlx(flatten)]
    #[serde(flatten)]
    pub versioned: Versioned,
    pub name: String,
    pub permissions: Vec<String>,
    #[serde(skip)]
    pub is_administrator: bool,
    #[serde(skip)]
    ever_held: bool,
}

impl Role {
    fn activity_values(&self) -> serde_json::Value {
        json!({"name": self.name, "permissions": self.permissions})
    }

    fn mutable(&self) -> Result<()> {
        if self.is_administrator {
            return Err(Kind::LifecycleConflict.into());
        }
        Ok(())
    }
}

pub async fn find(conn: &mut PgConnection, org: i64, role_id: i64) -> Result<Role> {
    sqlx::query_as(role_select!("AND r.id = $2"))
        .bind(org)
        .bind(role_id)
        .fetch_optional(conn)
        .await?
        .ok_or_else(|| Kind::NotFound.into())
}

pub async fn hold(conn: &mut PgConnection, org: i64, role_id: i64) -> Result<()> {
    sqlx::query("UPDATE roles SET ever_held = true WHERE organisation_id = $1 AND id = $2 AND NOT ever_held")
        .bind(org).bind(role_id).execute(conn).await?;
    Ok(())
}

pub async fn insert(
    conn: &mut PgConnection,
    org: i64,
    name: &str,
    permissions: &[String],
    administrator: bool,
    at: DateTime<Utc>,
) -> Result<Role> {
    let role_id = sqlx::query_scalar(
        "INSERT INTO roles (organisation_id, name, is_administrator, ever_held, created_at, updated_at)
         VALUES ($1, $2, $3, $3, $4, $4) RETURNING id",
    ).bind(org).bind(name).bind(administrator).bind(at).fetch_one(&mut *conn).await
        .map_err(|error| Problem::unique_violation(error, "roles_organisation_name_key", Kind::DuplicateName))?;
    write_permissions(conn, org, role_id, permissions, at).await?;
    find(conn, org, role_id).await
}

async fn write_permissions(
    conn: &mut PgConnection,
    org: i64,
    role_id: i64,
    permissions: &[String],
    at: DateTime<Utc>,
) -> Result<()> {
    sqlx::query(
        "DELETE FROM role_permissions rp USING permissions p
         WHERE rp.organisation_id = $1 AND rp.role_id = $2 AND rp.permission_id = p.id
           AND NOT (p.name = ANY($3))",
    )
    .bind(org)
    .bind(role_id)
    .bind(permissions)
    .execute(&mut *conn)
    .await?;
    sqlx::query(
        "INSERT INTO role_permissions (organisation_id, role_id, permission_id, created_at, updated_at)
         SELECT $1, $2, p.id, $4, $4 FROM permissions p WHERE p.name = ANY($3)
         ON CONFLICT (organisation_id, role_id, permission_id) DO NOTHING",
    ).bind(org).bind(role_id).bind(permissions).bind(at).execute(conn).await?;
    Ok(())
}

pub async fn list(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Role>>> {
    let mut tx = db::read_snapshot(&state.db).await?;
    let access = Access::from_path(&mut tx, &actor, &uri).await?;
    let page = PageQuery::read(&uri, false)?;
    let total = sqlx::query_scalar("SELECT count(*) FROM roles WHERE organisation_id = $1")
        .bind(access.organisation_id)
        .fetch_one(&mut *tx)
        .await?;
    let items = sqlx::query_as(role_select!(
        r#"ORDER BY r.created_at DESC, r.id::text COLLATE "C" OFFSET $2 LIMIT $3"#
    ))
    .bind(access.organisation_id)
    .bind(page.offset)
    .bind(page.limit)
    .fetch_all(&mut *tx)
    .await?;
    tx.commit().await?;
    Ok(Json(page.page(items, total)))
}

pub async fn create(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let org = {
        let mut conn = state.db.acquire().await?;
        let access = Access::from_path(&mut conn, &actor, request.uri()).await?;
        access.require("manage_roles")?;
        access.organisation_id
    };
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    let name = fields.required("name", |value| wire::name(value, 80));
    let permissions = fields.permissions(true);
    fields.finish()?;
    let permissions = permissions.expect("validated permissions");

    let mut tx = state.db.begin().await?;
    db::lock_organisation(&mut tx, org).await?;
    let access = Access::resolve(&mut tx, &actor, org).await?;
    access.require("manage_roles")?;
    access.can_delegate(&permissions)?;
    let activity = access.activity();
    let role = insert(
        &mut tx,
        org,
        &name.expect("validated name"),
        &permissions,
        false,
        activity.at,
    )
    .await?;
    let id = role.versioned.record.id;
    activity
        .record(&mut tx, "role", id, Change::Created(role.activity_values()))
        .await?;
    tx.commit().await?;
    Ok(db::created(
        format!("/organisations/{org}/roles/{id}"),
        role,
    ))
}

async fn authorised_target(conn: &mut PgConnection, access: &Access, id: i64) -> Result<Role> {
    let role = find(conn, access.organisation_id, id).await?;
    access.require("manage_roles")?;
    access.can_delegate(&role.permissions)?;
    Ok(role)
}

async fn target_path(state: &AppState, actor: &SignedIn, uri: &Uri) -> Result<(i64, i64)> {
    let mut tx = db::read_snapshot(&state.db).await?;
    let access = Access::from_path(&mut tx, actor, uri).await?;
    let id = wire::path_id(uri, 4, "roleId")?;
    authorised_target(&mut tx, &access, id).await?;
    tx.commit().await?;
    Ok((access.organisation_id, id))
}

pub async fn update(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Json<Role>> {
    let (org, id) = target_path(&state, &actor, request.uri()).await?;
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    fields.require_change(&["name", "permissions"]);
    let version = fields.required("version", wire::version);
    let name = fields.optional("name", |value| wire::name(value, 80));
    let permissions = fields.permissions(false);
    fields.finish()?;

    let mut tx = state.db.begin().await?;
    db::lock_organisation(&mut tx, org).await?;
    let access = Access::resolve(&mut tx, &actor, org).await?;
    let mut role = authorised_target(&mut tx, &access, id).await?;
    let name = name.as_deref().unwrap_or(&role.name);
    let permissions = permissions.as_deref().unwrap_or(&role.permissions);
    access.can_delegate(permissions)?;
    role.versioned.check(version.expect("validated version"))?;
    role.mutable()?;

    let mut changes = Changes::default();
    changes.field("name", role.name.as_str(), name);
    changes.field("permissions", role.permissions.as_slice(), permissions);
    if let Some(change) = changes.into_change("updated") {
        let activity = access.activity();
        sqlx::query(
            "UPDATE roles SET name = $3, updated_at = $4, version = version + 1
             WHERE organisation_id = $1 AND id = $2",
        )
        .bind(org)
        .bind(id)
        .bind(name)
        .bind(activity.at)
        .execute(&mut *tx)
        .await
        .map_err(|error| {
            Problem::unique_violation(error, "roles_organisation_name_key", Kind::DuplicateName)
        })?;
        if permissions != role.permissions {
            write_permissions(&mut tx, org, id, permissions, activity.at).await?;
        }
        activity.record(&mut tx, "role", id, change).await?;
        role = find(&mut tx, org, id).await?;
    }
    tx.commit().await?;
    Ok(Json(role))
}

pub async fn delete(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<StatusCode> {
    let (org, id) = target_path(&state, &actor, &uri).await?;
    let version = wire::delete_version(&uri)?;
    let mut tx = state.db.begin().await?;
    db::lock_organisation(&mut tx, org).await?;
    let access = Access::resolve(&mut tx, &actor, org).await?;
    let role = authorised_target(&mut tx, &access, id).await?;
    role.versioned.check(version)?;
    role.mutable()?;
    if role.ever_held {
        return Err(Kind::LifecycleConflict.into());
    }
    sqlx::query("DELETE FROM roles WHERE organisation_id = $1 AND id = $2")
        .bind(org)
        .bind(id)
        .execute(&mut *tx)
        .await?;
    access
        .activity()
        .record(&mut tx, "role", id, Change::Deleted(role.activity_values()))
        .await?;
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}
