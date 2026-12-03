use std::fmt::Write;

use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use laravel::auth::{Authenticated, RequestGuard};
use laravel::axum::extract::Request;
use laravel::container::singleton;
use laravel::http::{Request as LaravelRequest, Response};
use laravel::time::SignedDuration;
use laravel::{Result, hash};
use serde_json::json;
use sha2::{Digest, Sha256};

use crate::clock::{command_time, instant};
use crate::directory::user_json;
use crate::models::{Token, User};
use crate::problem::{Problem, empty, json_response};
use crate::wire::{self, Credentials};

#[singleton]
pub struct BearerTokens;

fn digest(token: &str) -> String {
    let mut hex = String::with_capacity(64);
    for byte in Sha256::digest(token.as_bytes()) {
        write!(hex, "{byte:02x}").expect("a String write is infallible");
    }
    hex
}

impl RequestGuard for BearerTokens {
    type User = User;

    async fn user(&self, request: &LaravelRequest) -> Result<Option<User>> {
        if request.headers().get_all("authorization").iter().count() != 1 {
            return Ok(None);
        }
        let Some(token) = request.bearer_token() else {
            return Ok(None);
        };
        let mut bytes = [0; 32];
        if token.len() != 43 || URL_SAFE_NO_PAD.decode_slice(token, &mut bytes) != Ok(32) {
            return Ok(None);
        }
        let row = Token::query()
            .filter(Token::digest.eq(digest(token)) & Token::expires_at.gt(command_time()))
            .first()
            .await?;
        match row {
            Some(row) => User::find(row.user_id).await,
            None => Ok(None),
        }
    }
}

pub async fn sign_in(request: Request) -> Result<Response> {
    wire::no_query(request.uri())?;
    let input = Credentials::read(request).await?;
    let Some(user) = User::by_email(&input.email).await? else {
        // Spend the configured bcrypt work for an unknown email as well.
        hash::make(&input.password).await?;
        return Err(Problem::Credentials.into());
    };
    Problem::Credentials.require(hash::check(&input.password, &user.password_hash).await)?;

    let mut random = [0; 32];
    getrandom::fill(&mut random).map_err(|_| Problem::Internal)?;
    let access_token = URL_SAFE_NO_PAD.encode(random);
    let now = command_time();
    let expires = now
        .checked_add(SignedDuration::from_hours(24))
        .map_err(|_| Problem::Internal)?;
    Token::create()
        .user_id(user.id)
        .digest(digest(&access_token))
        .issued_at(now)
        .expires_at(expires)
        .created_at(now)
        .updated_at(now)
        .await?;
    Ok(json_response(
        200,
        json!({
            "accessToken": access_token, "tokenType": "Bearer", "expiresAt": instant(expires)
        }),
    ))
}

pub async fn sign_out(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    wire::no_query(request.uri())?;
    let request = LaravelRequest::from_http(request);
    let bearer = request.bearer_token().ok_or(Problem::Unauthenticated)?;
    Token::query()
        .filter(Token::user_id.eq(user.id) & Token::digest.eq(digest(bearer)))
        .delete()
        .await?;
    Ok(empty(204))
}

pub async fn me(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    wire::no_query(request.uri())?;
    Ok(json_response(200, user_json(&user)))
}
