use axum::http::Uri;
use chrono::Utc;
use sqlx::{FromRow, PgConnection};

use crate::{
    auth::SignedIn,
    db::Activity,
    problem::{Kind, Result},
    wire,
};

pub mod memberships;
pub mod organisations;
pub mod roles;

#[derive(FromRow)]
pub struct Access {
    pub id: i64,
    pub organisation_id: i64,
    permissions: Vec<String>,
}

impl Access {
    pub async fn resolve(
        conn: &mut PgConnection,
        actor: &SignedIn,
        organisation_id: i64,
    ) -> Result<Self> {
        sqlx::query_as(
            "SELECT m.id, m.organisation_id,
                    ARRAY(SELECT p.name FROM role_permissions rp JOIN permissions p ON p.id = rp.permission_id
                          WHERE rp.organisation_id = m.organisation_id AND rp.role_id = m.role_id
                          ORDER BY p.id) AS permissions
             FROM memberships m WHERE m.organisation_id = $1 AND m.user_id = $2 AND m.state = 'active'",
        ).bind(organisation_id).bind(actor.user_id).fetch_optional(conn).await?
            .ok_or_else(|| Kind::NotFound.into())
    }

    pub async fn for_membership(
        conn: &mut PgConnection,
        organisation: i64,
        id: i64,
    ) -> Result<Option<Self>> {
        Ok(sqlx::query_as(
            "SELECT m.id, m.organisation_id,
                    ARRAY(SELECT p.name FROM role_permissions rp JOIN permissions p ON p.id = rp.permission_id
                          WHERE rp.organisation_id = m.organisation_id AND rp.role_id = m.role_id
                          ORDER BY p.id) AS permissions
             FROM memberships m WHERE m.organisation_id = $1 AND m.id = $2 AND m.state = 'active'",
        ).bind(organisation).bind(id).fetch_optional(conn).await?)
    }

    pub async fn from_path(conn: &mut PgConnection, actor: &SignedIn, uri: &Uri) -> Result<Self> {
        let id = wire::path_id(uri, 2, "organisationId")?;
        Self::resolve(conn, actor, id).await
    }

    pub fn grants(&self, permission: &str) -> bool {
        self.permissions.iter().any(|name| name == permission)
    }

    pub fn require(&self, permission: &str) -> Result<()> {
        if !self.grants(permission) {
            return Err(Kind::Forbidden.into());
        }
        Ok(())
    }

    pub fn can_delegate(&self, permissions: &[String]) -> Result<()> {
        if !permissions.iter().all(|permission| self.grants(permission)) {
            return Err(Kind::Forbidden.into());
        }
        Ok(())
    }

    pub fn activity(&self) -> Activity {
        Activity {
            organisation_id: self.organisation_id,
            actor_id: self.id,
            at: Utc::now(),
        }
    }
}
