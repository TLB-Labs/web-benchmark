use axum::{
    Json,
    extract::{Request, State},
    http::{StatusCode, Uri},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use loco_rs::{app::AppContext, controller::Routes};
use sea_orm::{
    ActiveModelTrait, ColumnTrait, EntityTrait, FromQueryResult, QueryFilter, QuerySelect,
    SelectExt, Set,
};
use serde_json::{Value, json};

use crate::{
    activity::Activity,
    auth::SignedIn,
    directory, jobs,
    models::{attachment, comment, task, work_order},
    notifications::{Batch, EventType},
    problem::Result,
    repository, responses,
    wire::{self, Page, PageQuery},
    work::{
        self, UNFINISHED_TASKS, changes,
        inputs::{Assignment, TASK_ACTIONS, TaskInput, TransitionInput},
        views,
    },
};

pub fn routes() -> Routes {
    Routes::new()
        .add(
            "/organisations/{organisationId}/work-orders/{workOrderId}/tasks",
            get(index).post(create),
        )
        .add(
            "/organisations/{organisationId}/tasks/{taskId}",
            get(show).patch(update).delete(delete),
        )
        .add(
            "/organisations/{organisationId}/tasks/{taskId}/transitions",
            post(transition),
        )
}

fn task_id(uri: &Uri) -> Result<i64> {
    wire::path_id(uri, 4, "taskId")
}

async fn index(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    let organisation = super::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    let order = work::visible_order(&tx, &access, wire::path_id(&uri, 4, "workOrderId")?).await?;
    let page = PageQuery::read(&uri, false)?;
    let (query, total) = work::count_page(&tx, work::order_tasks(&order), &page).await?;
    let rows = work::task_ordering(query).all(&tx).await?;
    let people = views::membership_references(
        &tx,
        organisation,
        rows.iter().filter_map(|task| task.assignee_membership_id),
    )
    .await?;
    let items = rows
        .iter()
        .map(|task| views::task(task, &people))
        .collect::<Result<Vec<_>>>()?;
    tx.commit().await?;
    Ok(Json(page.page(items, total)))
}

async fn show(State(ctx): State<AppContext>, actor: SignedIn, uri: Uri) -> Result<Json<Value>> {
    let organisation = super::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    let task = work::visible_task(&tx, &access, task_id(&uri)?).await?;
    wire::no_query(&uri)?;
    let body = views::task_detail(&tx, &task).await?;
    tx.commit().await?;
    Ok(Json(body))
}

async fn create(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let organisation = super::organisation_id(request.uri())?;
    let (tx, _, access) = super::begin_write(&ctx.db, organisation, &actor).await?;
    let order = work::visible_order(
        &tx,
        &access,
        wire::path_id(request.uri(), 4, "workOrderId")?,
    )
    .await?;
    work::allowed(work::can_manage_order(&access, &order))?;
    wire::no_query(request.uri())?;
    let input = TaskInput::read(wire::json(request).await?, None)?;
    let assignment = input.assignment(None);
    if let Some(assignee) = assignment.assignee {
        work::resolve_membership(&tx, organisation, assignee).await?;
    }
    let project = work::lock_active_project(&tx, organisation, order.project_id).await?;
    work::require_open(&order)?;
    if let Some(assignee) = assignment.assignee {
        let locked = work::lock_memberships(&tx, organisation, [assignee]).await?;
        work::check_eligibility(&tx, &locked, assignee, "be_assigned_tasks").await?;
    }

    let at = repository::command_time();
    let command = Activity::new(&tx, organisation, access.membership.id, at);
    let minutes = input.estimated_minutes.expect("validated minutes");
    let rate = input.hourly_rate_minor.expect("validated rate");
    if order.approved_at.is_some() {
        changes::check_budget(
            command,
            &project,
            i128::from(views::task_value(minutes, rate)),
        )
        .await?;
    }
    changes::check_overlap(command, &assignment, None).await?;
    let task = task::ActiveModel {
        organisation_id: Set(organisation),
        work_order_id: Set(order.id),
        assignee_membership_id: Set(assignment.assignee),
        title: Set(input.title.expect("validated title")),
        description: Set(input.description.flatten()),
        position: Set(input.position.expect("validated position")),
        estimated_minutes: Set(minutes),
        hourly_rate_minor: Set(rate),
        scheduled_start: Set(assignment.start),
        scheduled_end: Set(assignment.end),
        state: Set("to_do".into()),
        version: Set(1),
        created_at: Set(at),
        updated_at: Set(at),
        ..Default::default()
    }
    .insert(&tx)
    .await?;
    changes::task_activity(command, &task)
        .created("task", task.id, views::task_values(&task))
        .await?;
    changes::advance_order(command, &order).await?;
    let mut batch = Batch::default();
    batch.add(
        EventType::TaskAssigned,
        task.id,
        &order,
        Some(&task),
        [task.assignee_membership_id],
    );
    let job = batch.prepare(command).await?;
    let body = views::task_detail(&tx, &task).await?;
    tx.commit().await?;
    jobs::notify(&ctx, job).await;
    Ok(responses::created(
        format!("/organisations/{organisation}/tasks/{}", task.id),
        body,
    ))
}

async fn update(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let organisation = super::organisation_id(request.uri())?;
    let (tx, _, access) = super::begin_write(&ctx.db, organisation, &actor).await?;
    let task = work::visible_task(&tx, &access, task_id(request.uri())?).await?;
    let order = work::task_order(&tx, &task).await?;
    work::allowed(work::can_manage_order(&access, &order))?;
    wire::no_query(request.uri())?;
    let input = TaskInput::read(wire::json(request).await?, Some(&task))?;
    if let Some(Some(assignee)) = input.assignee_id {
        work::resolve_membership(&tx, organisation, assignee).await?;
    }
    repository::check_version(task.version, input.version.expect("validated version"))?;
    let project = work::lock_active_project(&tx, organisation, order.project_id).await?;
    work::require_open(&order)?;

    let assignment = input.assignment(Some(&task));
    work::lifecycle(
        task.state == "to_do"
            || (matches!(task.state.as_str(), "in_progress" | "blocked")
                && !input.edits_details()
                && assignment.assignee.is_some()),
    )?;
    let assignment_changed = assignment != Assignment::from(&task);
    if assignment_changed {
        let locked = work::lock_memberships(
            &tx,
            organisation,
            task.assignee_membership_id
                .into_iter()
                .chain(assignment.assignee),
        )
        .await?;
        if let Some(assignee) = assignment.assignee
            && Some(assignee) != task.assignee_membership_id
        {
            work::check_eligibility(&tx, &locked, assignee, "be_assigned_tasks").await?;
        }
    }
    let command = Activity::new(
        &tx,
        organisation,
        access.membership.id,
        repository::command_time(),
    );
    let minutes = input.estimated_minutes.unwrap_or(task.estimated_minutes);
    let rate = input.hourly_rate_minor.unwrap_or(task.hourly_rate_minor);
    if order.approved_at.is_some()
        && (minutes != task.estimated_minutes || rate != task.hourly_rate_minor)
    {
        let delta = views::task_value(minutes, rate)
            - views::task_value(task.estimated_minutes, task.hourly_rate_minor);
        changes::check_budget(command, &project, i128::from(delta)).await?;
    }
    if assignment_changed {
        changes::check_overlap(command, &assignment, Some(task.id)).await?;
    }
    let mut update: task::ActiveModel = task.clone().into();
    use task::Column::*;
    work::set(&mut update, Title, input.title);
    work::set(&mut update, Description, input.description);
    work::set(&mut update, Position, input.position);
    work::set(&mut update, EstimatedMinutes, input.estimated_minutes);
    work::set(&mut update, HourlyRateMinor, input.hourly_rate_minor);
    work::set(&mut update, AssigneeMembershipId, input.assignee_id);
    work::set(&mut update, ScheduledStart, input.scheduled_start);
    work::set(&mut update, ScheduledEnd, input.scheduled_end);
    let previous_assignee = task.assignee_membership_id;
    let task = if update.is_changed() {
        let task = changes::update_task(command, task, update, "updated").await?;
        changes::advance_order(command, &order).await?;
        task
    } else {
        task
    };
    let visible = work::visible_orders(&access)
        .filter(work_order::Column::Id.eq(order.id))
        .exists(&tx)
        .await?;
    let response = if visible {
        Json(views::task_detail(&tx, &task).await?).into_response()
    } else {
        StatusCode::NO_CONTENT.into_response()
    };
    let mut batch = Batch::default();
    if previous_assignee != task.assignee_membership_id {
        batch.add(
            EventType::TaskUnassigned,
            task.id,
            &order,
            Some(&task),
            [previous_assignee],
        );
        batch.add(
            EventType::TaskAssigned,
            task.id,
            &order,
            Some(&task),
            [task.assignee_membership_id],
        );
    }
    let job = batch.prepare(command).await?;
    tx.commit().await?;
    jobs::notify(&ctx, job).await;
    Ok(response)
}

async fn delete(State(ctx): State<AppContext>, actor: SignedIn, uri: Uri) -> Result<StatusCode> {
    let organisation = super::organisation_id(&uri)?;
    let (tx, _, access) = super::begin_write(&ctx.db, organisation, &actor).await?;
    let task = work::visible_task(&tx, &access, task_id(&uri)?).await?;
    let order = work::task_order(&tx, &task).await?;
    work::allowed(work::can_manage_order(&access, &order))?;
    repository::check_version(task.version, wire::delete_version(&uri)?)?;
    work::lock_active_project(&tx, organisation, order.project_id).await?;
    work::lifecycle(order.state == "draft" && task.state == "to_do")?;
    work::lock_memberships(&tx, organisation, task.assignee_membership_id).await?;

    let command = Activity::new(
        &tx,
        organisation,
        access.membership.id,
        repository::command_time(),
    );
    let keys = delete_children(command, &task).await?;
    task::Entity::delete_many()
        .filter(task::Column::OrganisationId.eq(organisation))
        .filter(task::Column::Id.eq(task.id))
        .exec(&tx)
        .await?;
    changes::task_activity(command, &task)
        .deleted("task", task.id, views::task_values(&task))
        .await?;
    changes::advance_order(command, &order).await?;
    tx.commit().await?;
    jobs::delete_files(&ctx, keys).await;
    Ok(StatusCode::NO_CONTENT)
}

async fn delete_children(command: Activity<'_>, task: &task::Model) -> Result<Vec<String>> {
    #[derive(FromQueryResult)]
    struct Comment {
        id: i64,
        author_membership_id: i64,
    }

    let parent = json!({"type": "task", "id": task.id.to_string()});
    let activity = command.with_ancestry("task", task.id, task.work_order_id);
    let comments = comment::Entity::find()
        .filter(comment::Column::OrganisationId.eq(command.organisation_id))
        .filter(comment::Column::TaskId.eq(task.id))
        .select_only()
        .columns([comment::Column::Id, comment::Column::AuthorMembershipId])
        .into_model::<Comment>()
        .all(command.db)
        .await?;
    if !comments.is_empty() {
        comment::Entity::delete_many()
            .filter(comment::Column::OrganisationId.eq(command.organisation_id))
            .filter(comment::Column::TaskId.eq(task.id))
            .exec(command.db)
            .await?;
        for comment in comments {
            activity
                .deleted(
                    "comment",
                    comment.id,
                    json!({
                        "parent": parent, "authorId": comment.author_membership_id.to_string(),
                    }),
                )
                .await?;
        }
    }
    let attachments = attachment::Entity::find()
        .filter(attachment::Column::OrganisationId.eq(command.organisation_id))
        .filter(attachment::Column::TaskId.eq(task.id))
        .all(command.db)
        .await?;
    let mut keys = Vec::with_capacity(attachments.len());
    if !attachments.is_empty() {
        attachment::Entity::delete_many()
            .filter(attachment::Column::OrganisationId.eq(command.organisation_id))
            .filter(attachment::Column::TaskId.eq(task.id))
            .exec(command.db)
            .await?;
        for row in attachments {
            activity
                .deleted(
                    "attachment",
                    row.id,
                    super::contributions::attachments::values(&row),
                )
                .await?;
            keys.push(row.object_key);
        }
    }
    Ok(keys)
}

async fn transition(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Json<Value>> {
    let organisation = super::organisation_id(request.uri())?;
    let (tx, _, access) = super::begin_write(&ctx.db, organisation, &actor).await?;
    let task = work::visible_task(&tx, &access, task_id(request.uri())?).await?;
    let order = work::task_order(&tx, &task).await?;
    let body = wire::transition_json(request, |action| {
        work::allowed(
            !TASK_ACTIONS.contains(&action)
                || work::can_manage_order(&access, &order)
                || (action != "cancel"
                    && task.assignee_membership_id == Some(access.membership.id)),
        )
    })
    .await?;
    let input = TransitionInput::read(body, TASK_ACTIONS)?;
    repository::check_version(task.version, input.version)?;
    work::lock_active_project(&tx, organisation, order.project_id).await?;
    work::require_open(&order)?;

    let (legal, state, action) = match input.action.as_str() {
        "start" => (
            task.state == "to_do" && task.assignee_membership_id.is_some(),
            "in_progress",
            "started",
        ),
        "block" => (task.state == "in_progress", "blocked", "blocked"),
        "unblock" => (task.state == "blocked", "in_progress", "unblocked"),
        "finish" => (task.state == "in_progress", "done", "finished"),
        "cancel" => (
            UNFINISHED_TASKS.contains(&task.state.as_str()),
            "cancelled",
            "cancelled",
        ),
        _ => unreachable!("validated task action"),
    };
    work::lifecycle(
        legal && (order.state != "draft" || (state == "cancelled" && task.state == "to_do")),
    )?;
    work::lock_memberships(&tx, organisation, task.assignee_membership_id).await?;

    let command = Activity::new(
        &tx,
        organisation,
        access.membership.id,
        repository::command_time(),
    );
    let mut update: task::ActiveModel = task.clone().into();
    update.state = Set(state.into());
    if let Some(reason) = input.reason {
        update.last_reason = Set(Some(reason));
    }
    update.actual_minutes = Set(input.actual_minutes);
    let task = changes::update_task(command, task, update, action).await?;
    let mut batch = Batch::default();
    if action == "blocked" {
        batch.add(
            EventType::TaskBlocked,
            task.id,
            &order,
            Some(&task),
            [Some(order.owner_membership_id)],
        );
    }
    if action == "started" && order.state == "approved" {
        let mut update: work_order::ActiveModel = order.clone().into();
        update.state = Set("in_progress".into());
        changes::update_order(command, order, update, "started").await?;
    } else {
        changes::advance_order(command, &order).await?;
    }
    let body = views::task_detail(&tx, &task).await?;
    let job = batch.prepare(command).await?;
    tx.commit().await?;
    jobs::notify(&ctx, job).await;
    Ok(Json(body))
}
