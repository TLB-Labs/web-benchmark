use std::collections::{BTreeMap, BTreeSet};

use axum::{
    Json, Router,
    extract::{Request, State},
    http::{StatusCode, Uri},
    routing::{get, patch},
};
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::{FromRow, PgConnection};

use crate::{
    AppState,
    auth::SignedIn,
    db::{Activity, Record, Reference},
    directory::Access,
    jobs::{self, Job},
    problem::{Kind, Result},
    wire::{self, Fields, Page, PageQuery},
    work::{self, input, orders::Order, tasks::Task},
};

pub fn routes() -> Router<AppState> {
    Router::new()
        .route(
            "/organisations/{organisationId}/notifications",
            get(list).patch(mark_read),
        )
        .route(
            "/organisations/{organisationId}/notifications/{notificationId}",
            patch(mark_read),
        )
}

// Declaration order is the event order on the wire.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Deserialize, Serialize)]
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

#[derive(Clone, Deserialize, Serialize)]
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
        order: &Order,
        task: Option<&Task>,
        recipients: impl IntoIterator<Item = Option<i64>>,
    ) {
        let recipients: BTreeSet<_> = recipients.into_iter().flatten().collect();
        if !recipients.is_empty() {
            self.events.push((
                Event {
                    kind,
                    record_id,
                    work_order_number: Some(order.number()),
                    work_order_title: Some(order.title().to_owned()),
                    task_title: task.map(|task| task.title().to_owned()),
                },
                recipients,
            ));
        }
    }

    pub async fn enqueue(mut self, conn: &mut PgConnection, activity: &Activity) -> Result<()> {
        if self.events.is_empty() {
            return Ok(());
        }
        let candidates: BTreeSet<_> = self
            .events
            .iter()
            .flat_map(|(_, ids)| ids.iter().copied())
            .filter(|id| *id != activity.actor_id)
            .collect();
        if candidates.is_empty() {
            return Ok(());
        }
        let active: Vec<i64> = sqlx::query_scalar(
            "SELECT id FROM memberships WHERE organisation_id = $1 AND id = ANY($2) AND state = 'active'",
        ).bind(activity.organisation_id).bind(candidates.into_iter().collect::<Vec<_>>())
            .fetch_all(&mut *conn).await?;
        let mut recipients: BTreeMap<i64, Vec<Event>> =
            active.into_iter().map(|id| (id, Vec::new())).collect();
        self.events
            .sort_by_cached_key(|(event, _)| (event.kind, event.record_id.to_string()));
        for (event, ids) in self.events {
            for id in ids {
                if let Some(events) = recipients.get_mut(&id) {
                    if !events.last().is_some_and(|last| {
                        last.kind == event.kind && last.record_id == event.record_id
                    }) {
                        events.push(event.clone());
                    }
                }
            }
        }
        if !recipients.is_empty() {
            let command_id: String = sqlx::query_scalar("SELECT gen_random_uuid()::text")
                .fetch_one(&mut *conn)
                .await?;
            jobs::enqueue(
                conn,
                Job::Notifications(Delivery {
                    organisation_id: activity.organisation_id,
                    actor_id: activity.actor_id,
                    at: activity.at,
                    command_id,
                    recipients,
                }),
            )
            .await?;
        }
        Ok(())
    }
}

pub async fn sign_off_members(
    conn: &mut PgConnection,
    access: &Access,
) -> Result<Vec<Option<i64>>> {
    Ok(sqlx::query_scalar("SELECT m.id FROM memberships m WHERE m.organisation_id = $1 AND m.state = 'active'
        AND 2 = (SELECT count(*) FROM role_permissions rp JOIN permissions p ON p.id = rp.permission_id
            WHERE rp.organisation_id = m.organisation_id AND rp.role_id = m.role_id
              AND p.name IN ('see_all_work', 'sign_off_work_orders'))")
        .bind(access.organisation_id).fetch_all(conn).await?)
}

#[derive(Deserialize, Serialize)]
pub struct Delivery {
    organisation_id: i64,
    actor_id: i64,
    at: DateTime<Utc>,
    command_id: String,
    recipients: BTreeMap<i64, Vec<Event>>,
}

impl Delivery {
    pub async fn write(&self, conn: &mut PgConnection) -> Result<()> {
        for (&recipient, events) in &self.recipients {
            let id: Option<i64> = sqlx::query_scalar(
                "INSERT INTO notifications (organisation_id, command_id, recipient_membership_id, actor_type,
                    actor_membership_id, event_at, created_at, updated_at)
                 VALUES ($1, $2::text::uuid, $3, 'membership', $4, $5, $5, $5)
                 ON CONFLICT (organisation_id, command_id, recipient_membership_id) DO NOTHING RETURNING id",
            ).bind(self.organisation_id).bind(&self.command_id).bind(recipient).bind(self.actor_id)
                .bind(self.at).fetch_optional(&mut *conn).await?;
            if let Some(id) = id {
                write_events(conn, self.organisation_id, id, self.at, events).await?;
            }
        }
        Ok(())
    }
}

pub async fn report_terminal(
    conn: &mut PgConnection,
    organisation: i64,
    report: i64,
    requester: i64,
    at: DateTime<Utc>,
    ready: bool,
) -> Result<()> {
    let id: Option<i64> = sqlx::query_scalar(
        "INSERT INTO notifications (organisation_id, command_id, recipient_membership_id, actor_type,
            report_id, event_at, created_at, updated_at)
         SELECT $1, gen_random_uuid(), $3, 'worker', $2, $4, $4, $4 FROM memberships
         WHERE organisation_id = $1 AND id = $3 AND state = 'active' FOR SHARE
         ON CONFLICT (report_id) DO NOTHING RETURNING id",
    ).bind(organisation).bind(report).bind(requester).bind(at).fetch_optional(&mut *conn).await?;
    if let Some(id) = id {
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
        write_events(conn, organisation, id, at, &[event]).await?;
    }
    Ok(())
}

async fn write_events(
    conn: &mut PgConnection,
    organisation: i64,
    notification: i64,
    at: DateTime<Utc>,
    events: &[Event],
) -> Result<()> {
    for (index, event) in events.iter().enumerate() {
        sqlx::query("INSERT INTO notification_events (organisation_id, notification_id, position, event,
            record_type, record_id, work_order_number, work_order_title, task_title, created_at, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $10)")
            .bind(organisation).bind(notification).bind(index as i32 + 1)
            .bind(event.kind.name()).bind(event.kind.record_type()).bind(event.record_id)
            .bind(event.work_order_number).bind(&event.work_order_title).bind(&event.task_title)
            .bind(at).execute(&mut *conn).await?;
    }
    Ok(())
}

#[derive(FromRow)]
struct Notification {
    #[sqlx(flatten)]
    record: Record,
    actor_membership_id: Option<i64>,
    actor_name: Option<String>,
    event_at: DateTime<Utc>,
    read_at: Option<DateTime<Utc>>,
    events: Value,
}

fn render(row: Notification) -> Value {
    let mut value = json!(row.record);
    value["actor"] = match row.actor_membership_id.zip(row.actor_name.as_deref()) {
        Some((id, name)) => json!(Reference { id, name }),
        None => json!({"type": "worker"}),
    };
    value["occurredAt"] = work::instant(Some(row.event_at));
    value["readAt"] = work::instant(row.read_at);
    value["events"] = row.events;
    value
}

async fn list(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    let (mut tx, access) = work::read_scope(&state, &actor, &uri).await?;
    let (pagination, filters) = PageQuery::with_filters(&uri, &[("read", input::query_bool)])?;
    let rows = work::page::<Notification>(
        &mut tx, &pagination,
        "SELECT n.*, u.name AS actor_name,
            (SELECT jsonb_agg(jsonb_build_object(
                'type', e.event, 'record', jsonb_build_object('type', e.record_type, 'id', e.record_id::text),
                'workOrderNumber', e.work_order_number, 'workOrderTitle', e.work_order_title, 'taskTitle', e.task_title
            ) ORDER BY e.position) FROM notification_events e WHERE e.organisation_id = n.organisation_id AND e.notification_id = n.id) AS events ",
        |query| {
            query.push("FROM notifications n LEFT JOIN memberships m ON m.organisation_id = n.organisation_id
                AND m.id = n.actor_membership_id LEFT JOIN users u ON u.id = m.user_id
                WHERE n.organisation_id = ").push_bind(access.organisation_id)
                .push(" AND n.recipient_membership_id = ").push_bind(access.id);
            if let Some(read) = filters.get("read") {
                query.push(if read == "true" { " AND n.read_at IS NOT NULL" } else { " AND n.read_at IS NULL" });
            }
        },
        " ORDER BY n.created_at DESC, n.id::text COLLATE \"C\"",
    ).await?;
    tx.commit().await?;
    Ok(Json(rows.map(render)))
}

async fn mark_read(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<StatusCode> {
    let mut tx = state.db.begin().await?;
    let access = Access::from_path(&mut tx, &actor, request.uri()).await?;
    let id = if request.uri().path().split('/').count() == 5 {
        let id = wire::path_id(request.uri(), 4, "notificationId")?;
        sqlx::query_scalar::<_, i64>("SELECT id FROM notifications WHERE organisation_id = $1 AND recipient_membership_id = $2 AND id = $3")
            .bind(access.organisation_id).bind(access.id).bind(id).fetch_optional(&mut *tx).await?
            .ok_or(Kind::NotFound)?;
        Some(id)
    } else {
        None
    };
    let mut fields = Fields::new(work::body(request).await?)?;
    fields.required("read", |value| match value.as_bool() {
        Some(true) => Ok(()),
        Some(false) => Err("invalid_value"),
        None => Err("invalid_type"),
    });
    fields.finish()?;
    sqlx::query("UPDATE notifications SET read_at = $4, updated_at = $4
        WHERE organisation_id = $1 AND recipient_membership_id = $2 AND ($3::bigint IS NULL OR id = $3) AND read_at IS NULL")
        .bind(access.organisation_id).bind(access.id).bind(id).bind(Utc::now()).execute(&mut *tx).await?;
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}
