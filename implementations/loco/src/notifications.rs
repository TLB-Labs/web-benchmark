use std::collections::{BTreeMap, BTreeSet};

use sea_orm::{
    ActiveModelTrait, ColumnTrait, ConnectionTrait, DatabaseTransaction, EntityTrait, QueryFilter,
    QuerySelect, Set, Statement, TryInsertResult,
};
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::{
    activity::Activity,
    directory,
    models::{membership, notification, notification_event, task, work_order},
    problem::Result,
    repository::Instant,
};

// Declaration order is the event order in a notification.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum EventType {
    TaskUnassigned,
    TaskAssigned,
    TaskBlocked,
    TaskReopened,
    WorkOrderApproved,
    WorkOrderSignedOff,
    WorkOrderSignOffRefused,
    WorkOrderOwnerChanged,
    WorkOrderCompleted,
    WorkOrderCancelled,
    CommentAdded,
    ReportReady,
    ReportFailed,
}

impl EventType {
    fn name(self) -> &'static str {
        match self {
            Self::TaskUnassigned => "task_unassigned",
            Self::TaskAssigned => "task_assigned",
            Self::TaskBlocked => "task_blocked",
            Self::TaskReopened => "task_reopened",
            Self::WorkOrderApproved => "work_order_approved",
            Self::WorkOrderSignedOff => "work_order_signed_off",
            Self::WorkOrderSignOffRefused => "work_order_sign_off_refused",
            Self::WorkOrderOwnerChanged => "work_order_owner_changed",
            Self::WorkOrderCompleted => "work_order_completed",
            Self::WorkOrderCancelled => "work_order_cancelled",
            Self::CommentAdded => "comment_added",
            Self::ReportReady => "report_ready",
            Self::ReportFailed => "report_failed",
        }
    }

    fn record_type(self) -> &'static str {
        match self {
            Self::TaskUnassigned | Self::TaskAssigned | Self::TaskBlocked | Self::TaskReopened => {
                "task"
            }
            Self::CommentAdded => "comment",
            Self::ReportReady | Self::ReportFailed => "report",
            _ => "work_order",
        }
    }
}

#[derive(Clone, Serialize, Deserialize)]
struct Event {
    kind: EventType,
    record_id: i64,
    work_order_number: Option<i64>,
    work_order_title: Option<String>,
    task_title: Option<String>,
}

#[derive(Default)]
pub struct Batch {
    events: Vec<(Event, BTreeSet<i64>)>,
}

impl Batch {
    pub fn add(
        &mut self,
        kind: EventType,
        record_id: i64,
        order: &work_order::Model,
        task: Option<&task::Model>,
        recipients: impl IntoIterator<Item = Option<i64>>,
    ) {
        let recipients: BTreeSet<_> = recipients.into_iter().flatten().collect();
        if !recipients.is_empty() {
            self.events.push((
                Event {
                    kind,
                    record_id,
                    work_order_number: Some(order.number),
                    work_order_title: Some(order.title.clone()),
                    task_title: task.map(|task| task.title.clone()),
                },
                recipients,
            ));
        }
    }

    pub async fn prepare(mut self, command: Activity<'_>) -> Result<Option<Delivery>> {
        let candidates: BTreeSet<_> = self
            .events
            .iter()
            .flat_map(|(_, ids)| ids.iter().copied())
            .filter(|id| *id != command.actor_id)
            .collect();
        if candidates.is_empty() {
            return Ok(None);
        }
        let active = directory::memberships(command.organisation_id)
            .filter(membership::Column::Id.is_in(candidates))
            .filter(membership::Column::State.eq("active"))
            .select_only()
            .column(membership::Column::Id)
            .into_tuple::<i64>()
            .all(command.db)
            .await?;
        let mut recipients: BTreeMap<i64, Vec<Event>> =
            active.into_iter().map(|id| (id, Vec::new())).collect();
        self.events
            .sort_by_cached_key(|(event, _)| (event.kind, event.record_id.to_string()));
        for (event, ids) in self.events {
            for id in ids {
                if let Some(events) = recipients.get_mut(&id)
                    && !events.last().is_some_and(|last| {
                        last.kind == event.kind && last.record_id == event.record_id
                    })
                {
                    events.push(event.clone());
                }
            }
        }
        Ok((!recipients.is_empty()).then(|| Delivery {
            organisation_id: command.organisation_id,
            actor_id: command.actor_id,
            at: command.at,
            command_id: Uuid::new_v4().to_string(),
            recipients,
        }))
    }
}

pub async fn sign_off_members(command: Activity<'_>) -> Result<Vec<Option<i64>>> {
    let rows = command
        .db
        .query_all_raw(Statement::from_sql_and_values(
            command.db.get_database_backend(),
            "SELECT m.id FROM memberships m
         WHERE m.organisation_id = $1 AND m.state = 'active'
           AND 2 = (SELECT count(*) FROM role_permissions rp
             JOIN permissions p ON p.id = rp.permission_id
             WHERE rp.organisation_id = m.organisation_id AND rp.role_id = m.role_id
               AND p.name IN ('see_all_work', 'sign_off_work_orders'))",
            [command.organisation_id.into()],
        ))
        .await?;
    rows.iter()
        .map(|row| Ok(Some(row.try_get("", "id")?)))
        .collect()
}

#[derive(Serialize, Deserialize)]
pub struct Delivery {
    organisation_id: i64,
    actor_id: i64,
    at: Instant,
    pub command_id: String,
    recipients: BTreeMap<i64, Vec<Event>>,
}

impl Delivery {
    pub async fn write(&self, db: &DatabaseTransaction) -> Result<()> {
        let command_id = Uuid::parse_str(&self.command_id)
            .map_err(|_| crate::problem::Problem::internal("decode notification command"))?;
        for (&recipient, events) in &self.recipients {
            let result = notification::Entity::insert(notification::ActiveModel {
                organisation_id: Set(self.organisation_id),
                command_id: Set(command_id),
                recipient_membership_id: Set(recipient),
                actor_type: Set("membership".into()),
                actor_membership_id: Set(Some(self.actor_id)),
                event_at: Set(self.at),
                created_at: Set(self.at),
                updated_at: Set(self.at),
                ..Default::default()
            })
            .on_conflict_do_nothing_on([
                notification::Column::OrganisationId,
                notification::Column::CommandId,
                notification::Column::RecipientMembershipId,
            ])
            .exec(db)
            .await?;
            if let TryInsertResult::Inserted(result) = result {
                write_events(
                    db,
                    self.organisation_id,
                    result.last_insert_id,
                    self.at,
                    events,
                )
                .await?;
            }
        }
        Ok(())
    }
}

pub async fn report_terminal(
    db: &DatabaseTransaction,
    organisation: i64,
    report: i64,
    requester: i64,
    at: Instant,
    ready: bool,
) -> Result<()> {
    let active = directory::memberships(organisation)
        .filter(membership::Column::Id.eq(requester))
        .filter(membership::Column::State.eq("active"))
        .lock_shared()
        .one(db)
        .await?;
    if active.is_none() {
        return Ok(());
    }
    let row = notification::ActiveModel {
        organisation_id: Set(organisation),
        command_id: Set(Uuid::new_v4()),
        recipient_membership_id: Set(requester),
        actor_type: Set("worker".into()),
        report_id: Set(Some(report)),
        event_at: Set(at),
        created_at: Set(at),
        updated_at: Set(at),
        ..Default::default()
    }
    .insert(db)
    .await?;
    let event = Event {
        kind: if ready {
            EventType::ReportReady
        } else {
            EventType::ReportFailed
        },
        record_id: report,
        work_order_number: None,
        work_order_title: None,
        task_title: None,
    };
    write_events(db, organisation, row.id, at, &[event]).await
}

async fn write_events(
    db: &DatabaseTransaction,
    organisation: i64,
    id: i64,
    at: Instant,
    events: &[Event],
) -> Result<()> {
    notification_event::Entity::insert_many(events.iter().enumerate().map(|(index, event)| {
        notification_event::ActiveModel {
            organisation_id: Set(organisation),
            notification_id: Set(id),
            position: Set(index as i32 + 1),
            event: Set(event.kind.name().into()),
            record_type: Set(event.kind.record_type().into()),
            record_id: Set(event.record_id),
            work_order_number: Set(event.work_order_number),
            work_order_title: Set(event.work_order_title.clone()),
            task_title: Set(event.task_title.clone()),
            created_at: Set(at),
            updated_at: Set(at),
            ..Default::default()
        }
    }))
    .exec_without_returning(db)
    .await?;
    Ok(())
}
