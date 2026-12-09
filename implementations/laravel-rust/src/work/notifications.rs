use std::collections::{BTreeMap, HashMap};

use laravel::Result;
use laravel::auth::Authenticated;
use laravel::axum::extract::Request;
use laravel::db::{self, Builder};
use laravel::http::Response;
use laravel::model::model;
use laravel::queue::{Attempt, Queueable, job};
use laravel::time::Timestamp;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use uuid::Uuid;

use crate::clock::{command_time, instant};
use crate::directory::{Member, get_page, page_json, reference};
use crate::jobs;
use crate::models::{Membership, User};
use crate::problem::{Problem, empty, json_response};
use crate::wire::{Page, contributions, path_id};

use super::models::{Task, WorkOrder};
use super::{read, reads::member_names, required};

#[model]
struct Notification {
    id: i64,
    organisation_id: i64,
    recipient_membership_id: i64,
    actor_membership_id: Option<i64>,
    event_at: Timestamp,
    read_at: Option<Timestamp>,
    created_at: Timestamp,
    updated_at: Timestamp,
}

impl Notification {
    fn for_recipient(actor: &Member) -> Builder<Self> {
        Self::query().filter(
            Self::organisation_id.eq(actor.membership.organisation_id)
                & Self::recipient_membership_id.eq(actor.membership.id),
        )
    }
}

#[model]
struct NotificationEvent {
    id: i64,
    organisation_id: i64,
    notification_id: i64,
    position: i32,
    event: String,
    record_type: String,
    record_id: i64,
    work_order_number: Option<i64>,
    work_order_title: Option<String>,
    task_title: Option<String>,
}

impl NotificationEvent {
    fn json(&self) -> Value {
        json!({
            "type": self.event, "record": {"type": self.record_type, "id": self.record_id.to_string()},
            "workOrderNumber": self.work_order_number, "workOrderTitle": self.work_order_title,
            "taskTitle": self.task_title,
        })
    }
}

pub async fn index(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    read(user, request, |actor, request| async move {
        let (page, filters) = Page::with_filters(request.uri(), |name, value| match name {
            "read" if matches!(value, "true" | "false") => Ok(()),
            "read" => Err("invalid_value"),
            _ => Err("unknown_field"),
        })?;
        let mut query = Notification::for_recipient(&actor);
        if let Some(read) = filters.get("read") {
            let unread = Notification::read_at.is_null();
            query = query.filter(if read == "true" { !unread } else { unread });
        }
        let (rows, total) = get_page(query, &page).await?;
        let organisation = actor.membership.organisation_id;
        let names = member_names(organisation, rows.iter().filter_map(|row| row.actor_membership_id)).await?;
        let ids: Vec<_> = rows.iter().map(|row| row.id).collect();
        let mut events: HashMap<i64, Vec<_>> = HashMap::new();
        if !ids.is_empty() {
            let items = NotificationEvent::query().filter(NotificationEvent::organisation_id.eq(organisation)
                & NotificationEvent::notification_id.is_in(ids))
                .order_by(NotificationEvent::position.asc()).get().await?;
            for item in items {
                events.entry(item.notification_id).or_default().push(item.json());
            }
        }
        let items = rows.into_iter().map(|row| {
            let author = match row.actor_membership_id {
                Some(id) => reference(id, names.get(&id).ok_or(Problem::Internal)?),
                None => json!({"type": "worker"}),
            };
            Ok(json!({
                "id": row.id.to_string(), "actor": author, "occurredAt": instant(row.event_at),
                "events": events.remove(&row.id).ok_or(Problem::Internal)?, "readAt": row.read_at.map(instant),
                "createdAt": instant(row.created_at), "updatedAt": instant(row.updated_at),
            }))
        }).collect::<Result<_>>()?;
        Ok(json_response(200, page_json(items, page, total)))
    }).await
}

pub async fn mark_all(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    mark(user, request, false).await
}

pub async fn mark_one(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    mark(user, request, true).await
}

async fn mark(user: User, request: Request, single: bool) -> Result<Response> {
    let organisation = path_id(request.uri(), 2, "organisationId")?;
    db::transaction(async |_| {
        let actor = Member::active(&user, organisation).await?;
        let mut query = Notification::for_recipient(&actor);
        if single {
            let id = path_id(request.uri(), 4, "notificationId")?;
            required(query.clone(), id).await?;
            query = query.filter(Notification::id.eq(id));
        }
        contributions::mark_read(request).await?;
        let now = command_time();
        query
            .filter(Notification::read_at.is_null())
            .update()
            .read_at(Some(now))
            .updated_at(now)
            .await?;
        Ok(empty(204))
    })
    .await
}

#[derive(Clone, Copy, Eq, PartialEq, Ord, PartialOrd, Serialize, Deserialize)]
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
    fn key(self) -> &'static str {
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
}

#[derive(Clone, Serialize, Deserialize)]
pub struct Event {
    kind: EventType,
    record_type: String,
    record_id: i64,
    order_number: Option<i64>,
    order_title: Option<String>,
    task_title: Option<String>,
}

impl Event {
    fn work(
        kind: EventType,
        record_type: &str,
        record_id: i64,
        order: &WorkOrder,
        task: Option<&Task>,
    ) -> Self {
        Self {
            kind,
            record_type: record_type.to_owned(),
            record_id,
            order_number: Some(order.number),
            order_title: Some(order.title.clone()),
            task_title: task.map(|task| task.title.clone()),
        }
    }

    pub fn order(kind: EventType, order: &WorkOrder) -> Self {
        Self::work(kind, "work_order", order.id, order, None)
    }

    pub fn task(kind: EventType, order: &WorkOrder, task: &Task) -> Self {
        Self::work(kind, "task", task.id, order, Some(task))
    }

    pub fn comment(id: i64, order: &WorkOrder, task: Option<&Task>) -> Self {
        Self::work(EventType::CommentAdded, "comment", id, order, task)
    }

    fn report(id: i64, ready: bool) -> Self {
        Self {
            kind: if ready {
                EventType::ReportReady
            } else {
                EventType::ReportFailed
            },
            record_type: "report".to_owned(),
            record_id: id,
            order_number: None,
            order_title: None,
            task_title: None,
        }
    }
}

#[derive(Default)]
pub struct NotificationBatch(BTreeMap<i64, Vec<Event>>);

impl NotificationBatch {
    pub fn add(&mut self, recipients: impl IntoIterator<Item = i64>, event: Event) {
        for id in recipients {
            self.0.entry(id).or_default().push(event.clone());
        }
    }

    pub fn assignment(&mut self, previous: Option<i64>, order: &WorkOrder, task: &Task) {
        if previous != task.assignee_membership_id {
            self.add(
                previous,
                Event::task(EventType::TaskUnassigned, order, task),
            );
            self.add(
                task.assignee_membership_id,
                Event::task(EventType::TaskAssigned, order, task),
            );
        }
    }

    pub async fn dispatch(mut self, actor: &Member, now: Timestamp) -> Result<()> {
        let organisation = actor.membership.organisation_id;
        self.0.remove(&actor.membership.id);
        if self.0.is_empty() {
            return Ok(());
        }
        let ids = self.0.keys().copied().collect::<Vec<_>>();
        let active = Membership::in_organisation(organisation)
            .filter(Membership::id.is_in(ids) & Membership::state.eq("active"))
            .get()
            .await?;
        let mut deliveries = Vec::with_capacity(active.len());
        for member in active {
            let mut events = self.0.remove(&member.id).expect("selected recipients");
            events.sort_by_cached_key(|event| (event.kind, event.record_id.to_string()));
            events.dedup_by_key(|event| (event.kind, event.record_id));
            deliveries.push(Delivery {
                recipient: member.id,
                events,
            });
        }
        if !deliveries.is_empty() {
            WriteNotifications {
                organisation,
                actor_id: actor.membership.id,
                now,
                command_id: Uuid::new_v4().to_string(),
                deliveries,
            }
            .dispatch()
            .await?;
        }
        Ok(())
    }
}

#[derive(Serialize, Deserialize)]
struct Delivery {
    recipient: i64,
    events: Vec<Event>,
}

#[derive(Queueable)]
pub struct WriteNotifications {
    organisation: i64,
    actor_id: i64,
    now: Timestamp,
    command_id: String,
    deliveries: Vec<Delivery>,
}

#[job(queue = "notifications", tries = 3, backoff = 2.seconds(), timeout = 125.seconds())]
impl WriteNotifications {
    async fn handle(self, attempt: &Attempt) -> Result<()> {
        let deadline = jobs::deadline();
        jobs::until(
            deadline,
            db::transaction(async |_| {
                jobs::bound_transaction(deadline).await?;
                for delivery in self.deliveries {
                    let write = NotificationWrite {
                        organisation: self.organisation,
                        recipient: delivery.recipient,
                        author: Some(self.actor_id),
                        report: None,
                        command: &self.command_id,
                        now: self.now,
                    };
                    write.insert(delivery.events).await?;
                }
                jobs::effect_committed(attempt).await
            }),
        )
        .await
        .map_err(jobs::redact)
    }
}

pub async fn report_notification(
    organisation: i64,
    recipient: i64,
    report: i64,
    ready: bool,
    now: Timestamp,
) -> Result<()> {
    let write = NotificationWrite {
        organisation,
        recipient,
        author: None,
        report: Some(report),
        command: &Uuid::new_v4().to_string(),
        now,
    };
    write.insert([Event::report(report, ready)]).await
}

struct NotificationWrite<'a> {
    organisation: i64,
    recipient: i64,
    author: Option<i64>,
    report: Option<i64>,
    command: &'a str,
    now: Timestamp,
}

impl NotificationWrite<'_> {
    async fn insert(self, events: impl IntoIterator<Item = Event>) -> Result<()> {
        let Self {
            organisation,
            recipient,
            author,
            report,
            command,
            now,
        } = self;
        let actor_type = if author.is_some() {
            "membership"
        } else {
            "worker"
        };
        let ids: Vec<(i64,)> = db::query!(
            "INSERT INTO notifications (organisation_id, recipient_membership_id, actor_type, actor_membership_id,
             report_id, command_id, event_at, created_at, updated_at)
             VALUES ({organisation}, {recipient}, {actor_type}, {author}, {report}, CAST({command} AS text)::uuid,
                     {now}, {now}, {now})
             ON CONFLICT DO NOTHING RETURNING id"
        ).select_as().await?;
        if let Some((id,)) = ids.first().copied() {
            let rows = events.into_iter().enumerate().map(|(index, event)| {
                db::values! {
                    organisation_id: organisation, notification_id: id, position: (index + 1) as i32,
                    event: event.kind.key(), record_type: event.record_type, record_id: event.record_id,
                    work_order_number: event.order_number, work_order_title: event.order_title,
                    task_title: event.task_title, created_at: now, updated_at: now,
                }
            }).collect::<Vec<_>>();
            db::table("notification_events").insert(rows).await?;
        }
        Ok(())
    }
}
