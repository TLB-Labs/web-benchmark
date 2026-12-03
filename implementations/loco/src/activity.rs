use sea_orm::{ActiveModelTrait, DatabaseTransaction, Set};
use serde_json::{Map, Value};

use crate::{models::activity_record, problem::Result, repository::Instant};

pub struct Activity<'a> {
    pub db: &'a DatabaseTransaction,
    pub organisation_id: i64,
    pub actor_id: i64,
    pub at: Instant,
}

impl Activity<'_> {
    pub async fn created(&self, kind: &str, id: i64, values: Value) -> Result<()> {
        self.record(kind, id, "created", None, Some(values)).await
    }

    pub async fn deleted(&self, kind: &str, id: i64, values: Value) -> Result<()> {
        self.record(kind, id, "deleted", Some(values), None).await
    }

    pub async fn changed(
        &self,
        kind: &str,
        id: i64,
        action: &str,
        before: Value,
        after: Value,
    ) -> Result<()> {
        let previous = before.as_object().expect("activity values are objects");
        let next = after.as_object().expect("activity values are objects");
        let mut old = Map::new();
        let mut new = Map::new();
        for (key, value) in previous {
            if value != &next[key] {
                old.insert(key.clone(), value.clone());
                new.insert(key.clone(), next[key].clone());
            }
        }
        if old.is_empty() {
            return Ok(());
        }
        self.record(kind, id, action, Some(old.into()), Some(new.into()))
            .await
    }

    async fn record(
        &self,
        kind: &str,
        id: i64,
        action: &str,
        before: Option<Value>,
        after: Option<Value>,
    ) -> Result<()> {
        activity_record::ActiveModel {
            organisation_id: Set(self.organisation_id),
            actor_membership_id: Set(self.actor_id),
            action: Set(action.into()),
            record_type: Set(kind.into()),
            record_id: Set(id),
            occurred_at: Set(self.at),
            before_values: Set(before),
            after_values: Set(after),
            created_at: Set(self.at),
            updated_at: Set(self.at),
            ..Default::default()
        }
        .insert(self.db)
        .await?;
        Ok(())
    }
}
