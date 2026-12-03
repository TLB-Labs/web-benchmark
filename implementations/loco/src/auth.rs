use std::{collections::BTreeSet, fs, sync::Arc};

use axum::{
    extract::FromRequestParts,
    http::{HeaderMap, header, request::Parts},
};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use chrono::TimeDelta;
use loco_rs::app::AppContext;
use sea_orm::{
    ActiveModelTrait, ColumnTrait, ConnectionTrait, EntityTrait, QueryFilter, Set,
    sea_query::{Expr, ExprTrait},
};
use sha2::{Digest, Sha256};
use tokio::{sync::Semaphore, task::spawn_blocking};

use crate::{
    models::token,
    problem::{Kind, Problem, Result},
    repository,
};

const BCRYPT_COST: u32 = 12;
// Public hash used to match the verification cost of an existing user.
pub const DUMMY_HASH: &str = "$2b$12$LQv3c1yqBWspvZRKWQwepO7Lf.FkannPIxyUODJ1kmAHs4zCl2KjG";

#[derive(Clone)]
pub struct Passwords(Arc<Semaphore>);

impl Passwords {
    pub fn for_host() -> loco_rs::Result<Self> {
        let cores = physical_cores().ok_or_else(|| {
            loco_rs::Error::Message("Cannot read the effective physical CPU allocation".into())
        })?;
        Ok(Self(Arc::new(Semaphore::new(cores))))
    }

    pub fn from_context(ctx: &AppContext) -> Result<Self> {
        ctx.shared_store
            .get()
            .ok_or_else(|| Problem::internal("load bcrypt service"))
    }

    async fn run<T: Send + 'static>(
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
            // The running operation owns its slot even when the request disconnects.
            let _permit = permit;
            work()
        })
        .await
        .map_err(|_| Problem::internal("join bcrypt operation"))?
        .map_err(|_| Problem::internal("bcrypt operation"))
    }

    pub async fn hash(&self, password: String) -> Result<String> {
        self.run(move || {
            bcrypt::hash_with_result(password, BCRYPT_COST)
                .map(|hash| hash.format_for_version(bcrypt::Version::TwoB))
        })
        .await
    }

    pub async fn verify(&self, password: String, hash: String) -> Result<bool> {
        self.run(move || bcrypt::verify(password, &hash)).await
    }
}

fn physical_cores() -> Option<usize> {
    let status = fs::read_to_string("/proc/self/status").ok()?;
    let allowed = status
        .lines()
        .find_map(|line| line.strip_prefix("Cpus_allowed_list:"))?;
    let mut cores = BTreeSet::new();
    for range in allowed.trim().split(',') {
        let (first, last) = range.split_once('-').unwrap_or((range, range));
        for cpu in first.parse::<u32>().ok()?..=last.parse::<u32>().ok()? {
            let siblings = fs::read_to_string(format!(
                "/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list"
            ))
            .ok()?;
            cores.insert(siblings);
        }
    }
    (!cores.is_empty()).then_some(cores.len())
}

fn digest(value: &str) -> String {
    hex::encode(Sha256::digest(value.as_bytes()))
}

fn bearer(headers: &HeaderMap) -> Option<&str> {
    let mut values = headers.get_all(header::AUTHORIZATION).iter();
    let header = values.next()?.to_str().ok()?;
    if values.next().is_some() {
        return None;
    }
    let (scheme, value) = header.split_once(' ')?;
    let value = value.trim_start_matches(' ');
    let mut bytes = [0; 32];
    (scheme.eq_ignore_ascii_case("Bearer")
        && value.len() == 43
        && URL_SAFE_NO_PAD.decode_slice(value, &mut bytes).ok()? == bytes.len())
    .then_some(value)
}

pub struct SignedIn {
    pub user_id: i64,
    token_id: i64,
}

impl FromRequestParts<AppContext> for SignedIn {
    type Rejection = Problem;

    async fn from_request_parts(parts: &mut Parts, ctx: &AppContext) -> Result<Self> {
        let token = bearer(&parts.headers).ok_or(Kind::Unauthenticated)?;
        let record = token::Entity::find()
            .filter(token::Column::Digest.eq(digest(token)))
            .filter(
                token::Column::ExpiresAt
                    .into_expr()
                    .gt(Expr::cust("statement_timestamp()")),
            )
            .one(&ctx.db)
            .await?
            .ok_or(Kind::Unauthenticated)?;
        Ok(Self {
            user_id: record.user_id,
            token_id: record.id,
        })
    }
}

pub async fn issue(
    db: &impl ConnectionTrait,
    user_id: i64,
) -> Result<(String, repository::Instant)> {
    let mut bytes = [0; 32];
    getrandom::fill(&mut bytes).map_err(|_| Problem::internal("create session token"))?;
    let value = URL_SAFE_NO_PAD.encode(bytes);
    let now = repository::command_time();
    let expires = now + TimeDelta::hours(24);
    token::ActiveModel {
        user_id: Set(user_id),
        digest: Set(digest(&value)),
        issued_at: Set(now),
        expires_at: Set(expires),
        created_at: Set(now),
        updated_at: Set(now),
        ..Default::default()
    }
    .insert(db)
    .await?;
    Ok((value, expires))
}

pub async fn revoke(db: &impl ConnectionTrait, actor: SignedIn) -> Result<()> {
    token::Entity::delete_by_id(actor.token_id)
        .filter(token::Column::UserId.eq(actor.user_id))
        .exec(db)
        .await?;
    Ok(())
}
