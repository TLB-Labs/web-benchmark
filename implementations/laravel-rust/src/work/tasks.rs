use laravel::Result;
use laravel::auth::{Authenticated, Authorizable};
use laravel::axum::extract::Request;
use laravel::db::{self, col};
use laravel::http::Response;
use laravel::time::{Timestamp, civil::DateTime};
use serde_json::json;

use crate::clock::{command_time, schedule_instant};
use crate::directory::{Ancestry, Member, page_json, record_with_ancestry};
use crate::models::User;
use crate::problem::{Problem, empty, json_response};
use crate::wire::{
    self, Page,
    work::{TASK_ACTIONS, TaskInput, TransitionBody},
};

use super::models::{Task, UNFINISHED_TASK_STATES, WorkOrder};
use super::{
    WorkPolicy, created, differences, eligible, lock_active_project, lock_memberships,
    order_target, orders, page, read, reads, resolve_membership, task_activity, task_target,
    visible_orders, write,
};

pub async fn index(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    read(user, request, |actor, request| async move {
        let order = order_target(&actor, request.uri()).await?;
        let parameters = Page::read(request.uri(), false)?;
        let (rows, total) = page(reads::task_order(Task::for_order(&order)), &parameters).await?;
        let names = reads::member_names(
            order.organisation_id,
            rows.iter().filter_map(|task| task.assignee_membership_id),
        )
        .await?;
        let items = rows
            .iter()
            .map(|task| reads::task_detail(task, &names))
            .collect::<Result<_>>()?;
        Ok(json_response(200, page_json(items, parameters, total)))
    })
    .await
}

pub async fn show(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    read(user, request, |actor, request| async move {
        let (task, _) = task_target(&actor, request.uri()).await?;
        wire::no_query(request.uri())?;
        representation(&task).await
    })
    .await
}

pub async fn create(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    write(user, request, |actor, request| async move {
        let order = order_target(&actor, request.uri()).await?;
        actor.authorize(WorkPolicy::manage_order, &order).await?;
        let input = TaskInput::read(request, true).await?;
        input.validate_schedule(None, None, None)?;
        let organisation = order.organisation_id;
        let assignee = input.assignee_id.flatten();
        resolve_membership(organisation, assignee).await?;
        let project = lock_active_project(organisation, order.project_id).await?;
        Problem::Lifecycle.require(order.is_open())?;
        let locked = lock_memberships(organisation, [assignee]).await?;
        if let Some(assignee) = assignee {
            eligible(&locked, assignee, "be_assigned_tasks").await?;
        }
        let minutes = input.estimated_minutes.unwrap();
        let rate = input.hourly_rate_minor.unwrap();
        if order.approved_at.is_some() {
            orders::check_budget(&project, i128::from(Task::value(minutes, rate))).await?;
        }
        let start = input.scheduled_start.flatten();
        let end = input.scheduled_end.flatten();
        check_overlap(organisation, None, assignee, start, end).await?;

        let now = command_time();
        let task = Task::create()
            .organisation_id(organisation)
            .work_order_id(order.id)
            .title(input.title.unwrap())
            .description(input.description.flatten())
            .position(input.position.unwrap())
            .estimated_minutes(minutes)
            .hourly_rate_minor(rate)
            .assignee_membership_id(assignee)
            .scheduled_start(start)
            .scheduled_end(end)
            .created_at(now)
            .updated_at(now)
            .await?;
        task_activity(&actor, &task, "created", now, (None, Some(task.values()))).await?;
        orders::advance(&order, now).await?;
        let names = reads::member_names(organisation, assignee).await?;
        Ok(created(
            organisation,
            "tasks",
            task.id,
            reads::task_detail(&task, &names)?,
        ))
    })
    .await
    // Task creation effects can be dispatched here after a successful commit.
}

pub async fn patch(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    write(user, request, |actor, request| async move {
        let (mut task, order) = task_target(&actor, request.uri()).await?;
        actor.authorize(WorkPolicy::manage_order, &order).await?;
        let input = TaskInput::read(request, false).await?;
        input.validate_schedule(
            task.assignee_membership_id,
            task.scheduled_start,
            task.scheduled_end,
        )?;
        let organisation = task.organisation_id;
        resolve_membership(organisation, input.assignee_id.flatten()).await?;
        Problem::StaleVersion.require(input.version == Some(task.version))?;
        let project = lock_active_project(organisation, order.project_id).await?;
        Problem::Lifecycle.require(
            order.is_open()
                && (task.state == "to_do"
                    || (matches!(task.state.as_str(), "in_progress" | "blocked")
                        && input.assignment_only())),
        )?;

        let original = task.clone();
        if let Some(title) = input.title {
            task.title = title;
        }
        if let Some(description) = input.description {
            task.description = description;
        }
        if let Some(position) = input.position {
            task.position = position;
        }
        if let Some(minutes) = input.estimated_minutes {
            task.estimated_minutes = minutes;
        }
        if let Some(rate) = input.hourly_rate_minor {
            task.hourly_rate_minor = rate;
        }
        if let Some(assignee) = input.assignee_id {
            task.assignee_membership_id = assignee;
        }
        if let Some(start) = input.scheduled_start {
            task.scheduled_start = start;
        }
        if let Some(end) = input.scheduled_end {
            task.scheduled_end = end;
        }

        let assignee_changed = task.assignee_membership_id != original.assignee_membership_id;
        let assignment_changed = assignee_changed
            || task.scheduled_start != original.scheduled_start
            || task.scheduled_end != original.scheduled_end;
        if assignment_changed {
            let locked = lock_memberships(
                organisation,
                [original.assignee_membership_id, task.assignee_membership_id],
            )
            .await?;
            if assignee_changed && let Some(assignee) = task.assignee_membership_id {
                eligible(&locked, assignee, "be_assigned_tasks").await?;
            }
        }
        if order.approved_at.is_some()
            && (task.estimated_minutes != original.estimated_minutes
                || task.hourly_rate_minor != original.hourly_rate_minor)
        {
            orders::check_budget(
                &project,
                i128::from(task.estimated_value() - original.estimated_value()),
            )
            .await?;
        }
        if assignment_changed {
            check_overlap(
                organisation,
                Some(task.id),
                task.assignee_membership_id,
                task.scheduled_start,
                task.scheduled_end,
            )
            .await?;
        }
        let now = command_time();
        if persist(&actor, &original, &mut task, "updated", now).await? {
            orders::advance(&order, now).await?;
        }
        if !visible_orders(&actor)
            .filter(WorkOrder::id.eq(order.id))
            .exists()
            .await?
        {
            return Ok(empty(204));
        }
        representation(&task).await
    })
    .await
    // Assignment effects can be dispatched here after a successful commit.
}

pub async fn transition(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    write(user, request, |actor, request| async move {
        let (mut task, mut order) = task_target(&actor, request.uri()).await?;
        let body = TransitionBody::read(request).await;
        if let Some(action) = body.action(&TASK_ACTIONS) {
            actor
                .authorize(WorkPolicy::transition_task, (&order, &task, action))
                .await?;
        }
        let input = body.validate(false).await?;
        Problem::StaleVersion.require(task.version == input.version)?;
        lock_active_project(task.organisation_id, order.project_id).await?;
        Problem::Lifecycle.require(order.is_open())?;
        let (allowed, state, action) = match input.action.as_str() {
            "start" => (
                task.state == "to_do" && task.assignee_membership_id.is_some(),
                "in_progress",
                "started",
            ),
            "block" => (task.state == "in_progress", "blocked", "blocked"),
            "unblock" => (task.state == "blocked", "in_progress", "unblocked"),
            "finish" => (task.state == "in_progress", "done", "finished"),
            "cancel" => (
                UNFINISHED_TASK_STATES.contains(&task.state.as_str()),
                "cancelled",
                "cancelled",
            ),
            _ => return Err(Problem::Internal.into()),
        };
        Problem::Lifecycle.require(
            allowed && (order.state != "draft" || (action == "cancelled" && task.state == "to_do")),
        )?;
        lock_memberships(task.organisation_id, [task.assignee_membership_id]).await?;

        let now = command_time();
        let original = task.clone();
        task.state = state.into();
        if let Some(reason) = input.reason {
            task.last_reason = Some(reason);
        }
        task.actual_minutes = input.actual_minutes;
        persist(&actor, &original, &mut task, action, now).await?;

        if action == "started" && order.state == "approved" {
            let before = order.values();
            order.state = "in_progress".into();
            orders::persist(&actor, &mut order, &before, "started", now).await?;
        } else {
            orders::advance(&order, now).await?;
        }
        representation(&task).await
    })
    .await
    // Task transition effects can be dispatched here after a successful commit.
}

pub async fn delete(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    write(user, request, |actor, request| async move {
        let (task, order) = task_target(&actor, request.uri()).await?;
        actor.authorize(WorkPolicy::manage_order, &order).await?;
        let version = wire::deletion_version(request.uri())?;
        Problem::StaleVersion.require(task.version == version)?;
        lock_active_project(task.organisation_id, order.project_id).await?;
        Problem::Lifecycle.require(order.state == "draft" && task.state == "to_do")?;
        lock_memberships(task.organisation_id, [task.assignee_membership_id]).await?;

        let now = command_time();
        delete_children(&actor, &task, now).await?;
        Task::for_order(&order)
            .filter(Task::id.eq(task.id))
            .delete()
            .await?;
        task_activity(&actor, &task, "deleted", now, (Some(task.values()), None)).await?;
        orders::advance(&order, now).await?;
        Ok(empty(204))
    })
    .await
    // The files ticket can carry object keys out of the transaction and enqueue deletions here.
}

async fn representation(task: &Task) -> Result<Response> {
    let names = reads::member_names(task.organisation_id, task.assignee_membership_id).await?;
    Ok(json_response(200, reads::task_detail(task, &names)?))
}

async fn check_overlap(
    organisation: i64,
    except: Option<i64>,
    assignee: Option<i64>,
    start: Option<DateTime>,
    end: Option<DateTime>,
) -> Result<()> {
    if let (Some(assignee), Some(start), Some(end)) = (assignee, start, end) {
        let mut query = Task::in_organisation(organisation).filter(
            Task::assignee_membership_id.eq(assignee)
                & Task::state.is_in(UNFINISHED_TASK_STATES)
                & Task::scheduled_start.lt(end)
                & Task::scheduled_end.gt(start),
        );
        if let Some(id) = except {
            query = query.filter(Task::id.ne(id));
        }
        Problem::ScheduleOverlap.require(!query.exists().await?)?;
    }
    Ok(())
}

pub async fn persist(
    actor: &Member,
    original: &Task,
    task: &mut Task,
    action: &str,
    now: Timestamp,
) -> Result<bool> {
    let mut changes = differences(&original.values(), &task.values());
    // Stored schedules can have microseconds even though the wire format shows milliseconds.
    for (field, before, after) in [
        (
            "scheduledStart",
            original.scheduled_start,
            task.scheduled_start,
        ),
        ("scheduledEnd", original.scheduled_end, task.scheduled_end),
    ] {
        if before != after {
            changes
                .before
                .insert(field.into(), json!(before.map(schedule_instant)));
            changes
                .after
                .insert(field.into(), json!(after.map(schedule_instant)));
        }
    }
    if !changes.changed() {
        return Ok(false);
    }

    task.version += 1;
    task.updated_at = now;
    Task::in_organisation(task.organisation_id)
        .filter(Task::id.eq(task.id))
        .update()
        .title(&task.title)
        .description(&task.description)
        .position(task.position)
        .estimated_minutes(task.estimated_minutes)
        .hourly_rate_minor(task.hourly_rate_minor)
        .actual_minutes(task.actual_minutes)
        .assignee_membership_id(task.assignee_membership_id)
        .scheduled_start(task.scheduled_start)
        .scheduled_end(task.scheduled_end)
        .state(&task.state)
        .last_reason(&task.last_reason)
        .version(task.version)
        .updated_at(now)
        .await?;
    task_activity(actor, task, action, now, changes.values()).await?;
    Ok(true)
}

async fn delete_children(actor: &Member, task: &Task, now: Timestamp) -> Result<()> {
    #[derive(db::FromRow)]
    struct Comment {
        id: i64,
        author_membership_id: i64,
    }

    #[derive(db::FromRow)]
    struct Attachment {
        id: i64,
        uploader_membership_id: i64,
        file_name: String,
        media_type: String,
        size_bytes: i32,
    }

    let scope = col("organisation_id").eq(task.organisation_id) & col("task_id").eq(task.id);
    let parent = json!({ "type": "task", "id": task.id.to_string() });
    let ancestry = || {
        Some(Ancestry {
            parent_type: "task",
            parent_id: task.id,
            work_order_id: task.work_order_id,
        })
    };
    let comments = db::table("comments").filter(scope.clone());
    let rows: Vec<Comment> = comments
        .clone()
        .select(["id", "author_membership_id"])
        .order_by(col("id").asc())
        .get()
        .await?;
    if !rows.is_empty() {
        comments.delete().await?;
    }
    for comment in rows {
        let before =
            json!({ "parent": parent, "authorId": comment.author_membership_id.to_string() });
        record_with_ancestry(
            &actor.membership,
            "deleted",
            ("comment", comment.id),
            now,
            (Some(before), None),
            ancestry(),
        )
        .await?;
    }
    let attachments = db::table("attachments").filter(scope);
    let rows: Vec<Attachment> = attachments
        .clone()
        .select([
            "id",
            "uploader_membership_id",
            "file_name",
            "media_type",
            "size_bytes",
        ])
        .order_by(col("id").asc())
        .get()
        .await?;
    if !rows.is_empty() {
        attachments.delete().await?;
    }
    for attachment in rows {
        let before = json!({
            "parent": parent, "uploaderId": attachment.uploader_membership_id.to_string(),
            "fileName": attachment.file_name, "mediaType": attachment.media_type, "sizeBytes": attachment.size_bytes,
        });
        record_with_ancestry(
            &actor.membership,
            "deleted",
            ("attachment", attachment.id),
            now,
            (Some(before), None),
            ancestry(),
        )
        .await?;
    }
    Ok(())
}
