use laravel::Result;
use laravel::auth::Authenticatable;
use laravel::db::{self, Builder};
use laravel::hash::PasswordHash;
use laravel::model::model;
use laravel::time::Timestamp;

#[model]
pub struct User {
    pub id: i64,
    pub name: String,
    pub email: String,
    #[serde(skip)]
    pub password_hash: PasswordHash,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

impl Authenticatable for User {
    type Id = i64;

    fn auth_id(&self) -> i64 {
        self.id
    }

    fn auth_password(&self) -> Option<&PasswordHash> {
        Some(&self.password_hash)
    }

    fn remember_token(&self) -> Option<&str> {
        None
    }
}

impl User {
    pub async fn by_email(email: &str) -> Result<Option<Self>> {
        Self::query()
            .filter(db::raw!("lower(btrim(email) COLLATE \"C\") = {email}"))
            .first()
            .await
    }
}

#[model]
pub struct Organisation {
    pub id: i64,
    pub name: String,
    pub currency: String,
    pub time_zone: String,
    #[default]
    pub version: i32,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

#[model]
pub struct Membership {
    pub id: i64,
    pub organisation_id: i64,
    pub user_id: Option<i64>,
    pub invited_email: Option<String>,
    pub role_id: i64,
    pub state: String,
    #[default]
    pub version: i32,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

impl Membership {
    pub fn in_organisation(organisation_id: i64) -> Builder<Self> {
        Self::query().filter(Self::organisation_id.eq(organisation_id))
    }

    pub fn invitations(email: &str) -> Builder<Self> {
        Self::query()
            .filter(Self::state.eq("invited"))
            .filter(db::raw!(
                "lower(btrim(invited_email) COLLATE \"C\") = {email}"
            ))
    }
}

#[model]
pub struct Role {
    pub id: i64,
    pub organisation_id: i64,
    pub name: String,
    #[default]
    pub is_administrator: bool,
    #[default]
    pub ever_held: bool,
    #[default]
    pub version: i32,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

impl Role {
    pub fn in_organisation(organisation_id: i64) -> Builder<Self> {
        Self::query().filter(Self::organisation_id.eq(organisation_id))
    }
}

#[model]
pub struct Token {
    pub id: i64,
    pub user_id: i64,
    pub digest: String,
    pub issued_at: Timestamp,
    pub expires_at: Timestamp,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}
