use sea_orm::{ActiveModelTrait, DatabaseTransaction, Set};
use serde_json::{Map, Value};

use crate::{models::activity_record, problem::Result, repository::Instant};

#[derive(Clone, Copy)]
pub struct Activity<'a> {
    pub db: &'a DatabaseTransaction,
    pub organisation_id: i64,
    pub actor_id: i64,
    pub at: Instant,
    ancestry: Option<(&'static str, i64, Option<i64>)>,
}

impl<'a> Activity<'a> {
    pub fn new(
        db: &'a DatabaseTransaction,
        organisation_id: i64,
        actor_id: i64,
        at: Instant,
    ) -> Self {
        Self {
            db,
            organisation_id,
            actor_id,
            at,
            ancestry: None,
        }
    }

    pub fn with_ancestry(
        mut self,
        parent_type: &'static str,
        parent_id: i64,
        work_order_id: impl Into<Option<i64>>,
    ) -> Self {
        self.ancestry = Some((parent_type, parent_id, work_order_id.into()));
        self
    }

    pub async fn created(&self, kind: &str, id: i64, values: Value) -> Result<()> {
        self.record(kind, id, "created", None, Some(values)).await
    }

    pub async fn comment_edited(&self, id: i64) -> Result<()> {
        self.record(
            "comment",
            id,
            "updated",
            Some(serde_json::json!({})),
            Some(serde_json::json!({})),
        )
        .await
    }

    pub async fn report_requested(&self, id: i64, values: Value) -> Result<()> {
        self.record("report", id, "requested", None, Some(values))
            .await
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
        self.changed_including(kind, id, action, before, after, |_| false)
            .await
    }

    pub async fn changed_including(
        &self,
        kind: &str,
        id: i64,
        action: &str,
        before: Value,
        after: Value,
        changed_at_stored_precision: impl Fn(&str) -> bool,
    ) -> Result<()> {
        let previous = before.as_object().expect("activity values are objects");
        let next = after.as_object().expect("activity values are objects");
        let mut old = Map::new();
        let mut new = Map::new();
        for (key, value) in previous {
            if value != &next[key] || changed_at_stored_precision(key) {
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
            parent_type: Set(self.ancestry.map(|(kind, _, _)| kind.into())),
            parent_id: Set(self.ancestry.map(|(_, id, _)| id)),
            work_order_id: Set(self.ancestry.and_then(|(_, _, id)| id)),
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
