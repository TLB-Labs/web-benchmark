use axum::Json;
use axum::http::{HeaderValue, StatusCode, header};
use axum::response::{IntoResponse, Response};
use chrono::{DateTime, SecondsFormat, Utc};
use serde::{Serialize, Serializer};
use serde_json::{Map, Value};
use sqlx::{FromRow, PgConnection, PgPool, Postgres, Transaction};

use crate::problem::{Kind, Result};

#[derive(Clone, FromRow, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Record {
    #[serde(serialize_with = "id_as_text")]
    pub id: i64,
    #[serde(serialize_with = "instant")]
    pub created_at: DateTime<Utc>,
    #[serde(serialize_with = "instant")]
    pub updated_at: DateTime<Utc>,
}

#[derive(Clone, FromRow, Serialize)]
pub struct Versioned {
    #[sqlx(flatten)]
    #[serde(flatten)]
    pub record: Record,
    pub version: i32,
}

impl Versioned {
    pub fn check(&self, expected: i32) -> Result<()> {
        if self.version != expected {
            return Err(Kind::StaleVersion.into());
        }
        Ok(())
    }
}

pub fn id_as_text<S: Serializer>(value: &i64, out: S) -> std::result::Result<S::Ok, S::Error> {
    out.collect_str(value)
}

pub fn instant<S: Serializer>(
    value: &DateTime<Utc>,
    out: S,
) -> std::result::Result<S::Ok, S::Error> {
    out.serialize_str(&value.to_rfc3339_opts(SecondsFormat::Millis, true))
}

#[derive(Serialize)]
pub struct Reference<'a> {
    #[serde(serialize_with = "id_as_text")]
    pub id: i64,
    pub name: &'a str,
}

pub async fn read_snapshot(pool: &PgPool) -> Result<Transaction<'static, Postgres>> {
    let mut tx = pool.begin().await?;
    sqlx::query("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        .execute(&mut *tx)
        .await?;
    Ok(tx)
}

pub async fn lock_email(conn: &mut PgConnection, email: &str) -> Result<()> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))")
        .bind(email)
        .execute(conn)
        .await?;
    Ok(())
}

pub async fn lock_organisation(conn: &mut PgConnection, id: i64) -> Result<()> {
    sqlx::query_scalar::<_, i64>("SELECT id FROM organisations WHERE id = $1 FOR UPDATE")
        .bind(id)
        .fetch_optional(conn)
        .await?
        .ok_or(Kind::NotFound)?;
    Ok(())
}

pub fn created(location: String, body: impl Serialize) -> Response {
    let location = HeaderValue::from_str(&location).expect("canonical path");
    (
        StatusCode::CREATED,
        [(header::LOCATION, location)],
        Json(body),
    )
        .into_response()
}

pub enum Change {
    Created(Value),
    Requested(Value),
    Updated {
        action: &'static str,
        before: Map<String, Value>,
        after: Map<String, Value>,
    },
    Deleted(Value),
}

pub struct Activity {
    pub organisation_id: i64,
    pub actor_id: i64,
    pub at: DateTime<Utc>,
}

pub struct WorkAncestry {
    pub parent_type: &'static str,
    pub parent_id: i64,
    pub work_order_id: Option<i64>,
}

impl Activity {
    pub async fn record(
        &self,
        conn: &mut PgConnection,
        record_type: &str,
        record_id: i64,
        change: Change,
    ) -> Result<()> {
        self.insert(conn, record_type, record_id, change, None)
            .await
    }

    pub async fn record_work(
        &self,
        conn: &mut PgConnection,
        record_type: &str,
        record_id: i64,
        change: Change,
        ancestry: WorkAncestry,
    ) -> Result<()> {
        self.insert(conn, record_type, record_id, change, Some(ancestry))
            .await
    }

    async fn insert(
        &self,
        conn: &mut PgConnection,
        record_type: &str,
        record_id: i64,
        change: Change,
        ancestry: Option<WorkAncestry>,
    ) -> Result<()> {
        let (action, before, after) = match change {
            Change::Requested(after) => ("requested", None, Some(after)),
            Change::Created(after) => ("created", None, Some(after)),
            Change::Updated {
                action,
                before,
                after,
            } => (
                action,
                Some(Value::Object(before)),
                Some(Value::Object(after)),
            ),
            Change::Deleted(before) => ("deleted", Some(before), None),
        };
        sqlx::query(
            "INSERT INTO activity_records
             (organisation_id, actor_membership_id, record_type, record_id, action,
              before_values, after_values, occurred_at, created_at, updated_at,
              parent_type, parent_id, work_order_id)
             VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $8, $8, $9, $10, $11)",
        )
        .bind(self.organisation_id)
        .bind(self.actor_id)
        .bind(record_type)
        .bind(record_id)
        .bind(action)
        .bind(before)
        .bind(after)
        .bind(self.at)
        .bind(ancestry.as_ref().map(|value| value.parent_type))
        .bind(ancestry.as_ref().map(|value| value.parent_id))
        .bind(ancestry.as_ref().and_then(|value| value.work_order_id))
        .execute(conn)
        .await?;
        Ok(())
    }
}

#[derive(Default)]
pub struct Changes {
    before: Map<String, Value>,
    after: Map<String, Value>,
}

impl Changes {
    pub fn between(before: Value, after: Value) -> Self {
        let mut changes = Self::default();
        for (name, value) in after.as_object().expect("public fields") {
            changes.field(name, &before[name], value);
        }
        changes
    }

    pub fn field<T: Serialize + PartialEq>(&mut self, name: &str, before: T, after: T) {
        if before != after {
            self.before
                .insert(name.to_owned(), serde_json::json!(before));
            self.after.insert(name.to_owned(), serde_json::json!(after));
        }
    }

    pub fn into_change(self, action: &'static str) -> Option<Change> {
        if self.after.is_empty() {
            return None;
        }
        Some(Change::Updated {
            action,
            before: self.before,
            after: self.after,
        })
    }
}
