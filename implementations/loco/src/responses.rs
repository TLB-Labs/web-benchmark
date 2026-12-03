use axum::{
    Json,
    http::{HeaderValue, StatusCode, header},
    response::{IntoResponse, Response},
};
use chrono::SecondsFormat;
use serde_json::{Value, json};

use crate::{
    models::{membership, organisation, role, user},
    repository::Instant,
};

pub fn instant(value: Instant) -> String {
    value.to_utc().to_rfc3339_opts(SecondsFormat::Millis, true)
}

pub fn user(record: &user::Model) -> Value {
    json!({
        "id": record.id.to_string(),
        "name": record.name,
        "email": record.email.trim_matches(' ').to_ascii_lowercase(),
        "createdAt": instant(record.created_at),
        "updatedAt": instant(record.updated_at),
    })
}

pub fn organisation_values(record: &organisation::Model) -> Value {
    json!({"name": record.name, "currency": record.currency, "timeZone": record.time_zone})
}

pub fn organisation(record: &organisation::Model) -> Value {
    versioned(
        record.id,
        record.version,
        record.created_at,
        record.updated_at,
        organisation_values(record),
    )
}

pub fn role_values(record: &role::Model, permissions: &[String]) -> Value {
    json!({"name": record.name, "permissions": permissions})
}

pub fn role(record: &role::Model, permissions: &[String]) -> Value {
    versioned(
        record.id,
        record.version,
        record.created_at,
        record.updated_at,
        role_values(record, permissions),
    )
}

pub fn membership_values(record: &membership::Model, user: Option<&user::Model>) -> Value {
    let email = user
        .map(|user| user.email.as_str())
        .or(record.invited_email.as_deref());
    json!({
        "userId": record.user_id.map(|id| id.to_string()),
        "name": user.map(|user| &user.name),
        "email": email.map(|email| email.trim_matches(' ').to_ascii_lowercase()),
        "roleId": record.role_id.to_string(),
        "state": record.state,
    })
}

pub fn membership(
    record: &membership::Model,
    role: &role::Model,
    user: Option<&user::Model>,
    show_email: bool,
) -> Value {
    let mut public = membership_values(record, user);
    let fields = public
        .as_object_mut()
        .expect("membership values are an object");
    fields.remove("roleId");
    if !show_email {
        fields.remove("email");
    }
    fields.insert("role".into(), reference(role.id, &role.name));
    versioned(
        record.id,
        record.version,
        record.created_at,
        record.updated_at,
        public,
    )
}

pub fn reference(id: i64, name: &str) -> Value {
    json!({"id": id.to_string(), "name": name})
}

pub fn versioned(
    id: i64,
    version: i32,
    created: Instant,
    updated: Instant,
    mut body: Value,
) -> Value {
    body["version"] = json!(version);
    record(id, created, updated, body)
}

pub fn record(id: i64, created: Instant, updated: Instant, mut body: Value) -> Value {
    body["id"] = json!(id.to_string());
    body["createdAt"] = json!(instant(created));
    body["updatedAt"] = json!(instant(updated));
    body
}

pub fn created(location: String, body: Value) -> Response {
    located(StatusCode::CREATED, location, body)
}

pub fn located(status: StatusCode, location: String, body: Value) -> Response {
    let location = HeaderValue::from_str(&location).expect("canonical item path");
    (status, [(header::LOCATION, location)], Json(body)).into_response()
}
