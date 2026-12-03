use std::sync::Arc;

use axum::{
    Json,
    extract::{FromRequestParts, Request, State},
    http::{HeaderMap, StatusCode, Uri, header, request::Parts},
};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use chrono::{DateTime, Utc};
use serde::Serialize;
use sha2::{Digest, Sha256};
use sqlx::{FromRow, PgConnection};
use tokio::{sync::Semaphore, task::spawn_blocking};

use crate::{
    AppState,
    db::{Record, instant},
    problem::{Kind, Problem, Result},
    wire::{self, Fields},
};

const BCRYPT_COST: u32 = 12;
// Public timing salt/cost fixture used only when no user matches. A verification
// against this hash can never create a session.
const DUMMY_HASH: &str = "$2b$12$LQv3c1yqBWspvZRKWQwepO7Lf.FkannPIxyUODJ1kmAHs4zCl2KjG";

#[derive(Clone)]
pub struct Passwords(Arc<Semaphore>);

impl Passwords {
    pub fn new(physical_cores: usize) -> Self {
        Self(Arc::new(Semaphore::new(physical_cores)))
    }

    async fn blocking<T: Send + 'static>(
        &self,
        work: impl FnOnce() -> bcrypt::BcryptResult<T> + Send + 'static,
    ) -> Result<T> {
        let permit = self
            .0
            .clone()
            .acquire_owned()
            .await
            .map_err(|_| Problem::internal("acquire bcrypt permit"))?;
        spawn_blocking(move || {
            // A cancelled request cannot release a running operation's permit.
            let _permit = permit;
            work()
        })
        .await
        .map_err(|_| Problem::internal("join bcrypt operation"))?
        .map_err(|_| Problem::internal("bcrypt operation"))
    }

    pub async fn hash(&self, password: String) -> Result<String> {
        self.blocking(move || {
            bcrypt::hash_with_result(password, BCRYPT_COST)
                .map(|hash| hash.format_for_version(bcrypt::Version::TwoB))
        })
        .await
    }

    async fn verify(&self, password: String, hash: String) -> Result<bool> {
        self.blocking(move || bcrypt::verify(password, &hash)).await
    }
}

fn digest(token: &str) -> String {
    hex::encode(Sha256::digest(token.as_bytes()))
}

fn token(headers: &HeaderMap) -> Option<&str> {
    let mut values = headers.get_all(header::AUTHORIZATION).iter();
    let value = values.next()?.to_str().ok()?;
    if values.next().is_some() {
        return None;
    }
    let (scheme, token) = value.split_once(' ')?;
    let token = token.trim_start_matches(' ');
    if !scheme.eq_ignore_ascii_case("Bearer") || token.len() != 43 {
        return None;
    }
    let mut bytes = [0; 32];
    (URL_SAFE_NO_PAD.decode_slice(token, &mut bytes).ok()? == 32).then_some(token)
}

#[derive(FromRow)]
pub struct SignedIn {
    pub user_id: i64,
    token_id: i64,
}

impl FromRequestParts<AppState> for SignedIn {
    type Rejection = Problem;

    async fn from_request_parts(parts: &mut Parts, state: &AppState) -> Result<Self> {
        let digest = digest(token(&parts.headers).ok_or(Kind::Unauthenticated)?);
        sqlx::query_as(
            "SELECT id AS token_id, user_id FROM tokens
             WHERE digest = $1 AND expires_at > statement_timestamp()",
        )
        .bind(digest)
        .fetch_optional(&state.db)
        .await?
        .ok_or_else(|| Kind::Unauthenticated.into())
    }
}

#[derive(FromRow, Serialize)]
pub struct User {
    #[sqlx(flatten)]
    #[serde(flatten)]
    pub record: Record,
    pub name: String,
    pub email: String,
}

pub async fn user_by_email(conn: &mut PgConnection, email: &str) -> Result<Option<User>> {
    Ok(sqlx::query_as(
        r#"SELECT id, name, lower(btrim(email) COLLATE "C") AS email, created_at, updated_at
           FROM users WHERE lower(btrim(email) COLLATE "C") = $1"#,
    )
    .bind(email)
    .fetch_optional(conn)
    .await?)
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Session {
    access_token: String,
    token_type: &'static str,
    #[serde(serialize_with = "instant")]
    expires_at: DateTime<Utc>,
}

pub async fn create_session(
    State(state): State<AppState>,
    request: Request,
) -> Result<Json<Session>> {
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    let email = fields.required("email", wire::email);
    let password = fields.required("password", wire::password);
    fields.finish()?;

    let user: Option<(i64, String)> = sqlx::query_as(
        r#"SELECT id, password_hash FROM users WHERE lower(btrim(email) COLLATE "C") = $1"#,
    )
    .bind(email.expect("validated email"))
    .fetch_optional(&state.db)
    .await?;
    let (user_id, hash) = user.map_or((None, DUMMY_HASH.to_owned()), |(id, hash)| (Some(id), hash));
    let valid = state
        .passwords
        .verify(password.expect("validated password"), hash)
        .await?;
    let user_id = user_id.filter(|_| valid).ok_or(Kind::InvalidCredentials)?;

    let mut random = [0; 32];
    getrandom::fill(&mut random).map_err(|_| Problem::internal("generate session token"))?;
    let access_token = URL_SAFE_NO_PAD.encode(random);
    let expires_at = sqlx::query_scalar(
        "INSERT INTO tokens (user_id, digest, issued_at, expires_at)
         VALUES ($1, $2, statement_timestamp(), statement_timestamp() + interval '24 hours')
         RETURNING expires_at",
    )
    .bind(user_id)
    .bind(digest(&access_token))
    .fetch_one(&state.db)
    .await?;
    Ok(Json(Session {
        access_token,
        token_type: "Bearer",
        expires_at,
    }))
}

pub async fn delete_session(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<StatusCode> {
    wire::no_query(&uri)?;
    sqlx::query("DELETE FROM tokens WHERE id = $1 AND user_id = $2")
        .bind(actor.token_id)
        .bind(actor.user_id)
        .execute(&state.db)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}

pub async fn me(State(state): State<AppState>, actor: SignedIn, uri: Uri) -> Result<Json<User>> {
    wire::no_query(&uri)?;
    let user = sqlx::query_as(
        r#"SELECT id, name, lower(btrim(email) COLLATE "C") AS email, created_at, updated_at
           FROM users WHERE id = $1"#,
    )
    .bind(actor.user_id)
    .fetch_optional(&state.db)
    .await?
    .ok_or(Kind::Unauthenticated)?;
    Ok(Json(user))
}
