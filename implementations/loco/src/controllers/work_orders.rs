use axum::{
    Json,
    extract::{Request, State},
    http::{StatusCode, Uri},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use loco_rs::{app::AppContext, controller::Routes};
use sea_orm::{ActiveModelTrait, ColumnTrait, Condition, QueryFilter, QueryOrder, SelectExt, Set};
use serde_json::Value;

use crate::{
    activity::Activity,
    auth::SignedIn,
    clock, directory, jobs,
    models::{project, task, work_order},
    notifications::{self, Batch, EventType},
    problem::{Kind, Problem, Result},
    repository, responses,
    wire::{self, Page, PageQuery},
    work::{
        self, OPEN_ORDERS, UNFINISHED_TASKS, changes,
        inputs::{ORDER_ACTIONS, ORDER_FILTERS, OrderInput, TransitionInput},
        views,
    },
};

pub fn routes() -> Routes {
    Routes::new()
        .add(
            "/organisations/{organisationId}/work-orders",
            get(index).post(create),
        )
        .add(
            "/organisations/{organisationId}/work-orders/{workOrderId}",
            get(show).patch(update),
        )
        .add(
            "/organisations/{organisationId}/work-orders/{workOrderId}/transitions",
            post(transition),
        )
}

fn order_id(uri: &Uri) -> Result<i64> {
    wire::path_id(uri, 4, "workOrderId")
}

async fn index(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    use work_order::Column::*;
    let organisation = super::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    let (page, filters) = PageQuery::with_filters(&uri, ORDER_FILTERS)?;
    let today = clock::local_date(&ctx, &tx, organisation).await?;
    let mut query = work::visible_orders(&access);
    for (name, column) in [("projectId", ProjectId), ("ownerId", OwnerMembershipId)] {
        if let Some(id) = filters.get(name).and_then(|v| wire::positive_id(v)) {
            query = query.filter(column.eq(id));
        }
    }
    for (name, column) in [("state", State), ("priority", Priority)] {
        if let Some(value) = filters.get(name) {
            query = query.filter(column.eq(value));
        }
    }
    if let Some(assignee) = filters.get("assigneeId").and_then(|v| wire::positive_id(v)) {
        query = query.filter(Id.in_subquery(work::assigned_order_ids(organisation, assignee)));
    }
    if !filters.get("includeArchived").is_some_and(|v| v == "true") {
        query = query.filter(ProjectId.in_subquery(work::active_project_ids(organisation)));
    }
    if let Some(value) = filters.get("overdue") {
        let overdue = Condition::all()
            .add(DueDate.is_not_null())
            .add(DueDate.lt(today))
            .add(State.is_in(OPEN_ORDERS.iter().copied()));
        query = query.filter(if value == "true" {
            overdue
        } else {
            overdue.not()
        });
    }
    if let Some(q) = filters.get("q") {
        let mut matching = Condition::any().add(work::literal_substring(Title, q));
        if let Some(number) = wire::positive_id(q.trim_matches(' ')) {
            matching = matching.add(Number.eq(number));
        }
        query = query.filter(matching);
    }
    let (query, total) = work::count_page(&tx, query, &page).await?;
    let rows = query
        .find_also_related(project::Entity)
        .order_by_desc(Number)
        .all(&tx)
        .await?;
    let owners = views::membership_references(
        &tx,
        organisation,
        rows.iter().map(|(order, _)| order.owner_membership_id),
    )
    .await?;
    let items = rows
        .into_iter()
        .map(|(order, project)| {
            let project = project.ok_or_else(|| Problem::internal("resolve work order project"))?;
            let owner = views::membership_reference(&owners, order.owner_membership_id)?;
            Ok(views::order_summary(&order, &project, owner, today))
        })
        .collect::<Result<Vec<_>>>()?;
    tx.commit().await?;
    Ok(Json(page.page(items, total)))
}

async fn show(State(ctx): State<AppContext>, actor: SignedIn, uri: Uri) -> Result<Json<Value>> {
    let organisation = super::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    let order = work::visible_order(&tx, &access, order_id(&uri)?).await?;
    wire::no_query(&uri)?;
    let today = clock::local_date(&ctx, &tx, organisation).await?;
    let body = views::order_detail(&tx, &order, today).await?;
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
    access.require("manage_work_orders")?;
    wire::no_query(request.uri())?;
    let input = OrderInput::read(wire::json(request).await?, true)?;
    let project_id = input.project_id.expect("validated project ID");
    let owner = input.owner_id.expect("validated owner ID");
    work::visible_projects(&access)
        .filter(project::Column::Id.eq(project_id))
        .one(&tx)
        .await?
        .ok_or(Kind::NotFound)?;
    work::resolve_membership(&tx, organisation, owner).await?;
    work::lock_active_project(&tx, organisation, project_id).await?;
    let locked = work::lock_memberships(&tx, organisation, [owner]).await?;
    work::check_eligibility(&tx, &locked, owner, "own_work_orders").await?;

    let at = repository::command_time();
    let command = Activity::new(&tx, organisation, access.membership.id, at);
    let number = changes::next_number(command).await?;
    let order = work_order::ActiveModel {
        organisation_id: Set(organisation),
        project_id: Set(project_id),
        owner_membership_id: Set(owner),
        number: Set(number),
        title: Set(input.title.expect("validated title")),
        description: Set(input.description.flatten()),
        priority: Set(input.priority.unwrap_or_else(|| "normal".into())),
        due_date: Set(input.due_date.flatten()),
        state: Set("draft".into()),
        version: Set(1),
        created_at: Set(at),
        updated_at: Set(at),
        ..Default::default()
    }
    .insert(&tx)
    .await?;
    changes::order_activity(command, &order)
        .created("work_order", order.id, views::order_values(&order))
        .await?;
    let response = if access.allows("see_all_work") || owner == access.membership.id {
        let today = clock::local_date(&ctx, &tx, organisation).await?;
        let body = views::order_detail(&tx, &order, today).await?;
        responses::created(
            format!("/organisations/{organisation}/work-orders/{}", order.id),
            body,
        )
    } else {
        StatusCode::CREATED.into_response()
    };
    tx.commit().await?;
    Ok(response)
}

async fn update(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let organisation = super::organisation_id(request.uri())?;
    let (tx, _, access) = super::begin_write(&ctx.db, organisation, &actor).await?;
    let order = work::lock_visible_order(&tx, &access, order_id(request.uri())?).await?;
    work::allowed(work::can_manage_order(&access, &order))?;
    wire::no_query(request.uri())?;
    let input = OrderInput::read(wire::json(request).await?, false)?;
    if let Some(owner) = input.owner_id {
        work::resolve_membership(&tx, organisation, owner).await?;
    }
    repository::check_version(order.version, input.version.expect("validated version"))?;
    work::lock_active_project(&tx, organisation, order.project_id).await?;
    work::require_open(&order)?;

    if let Some(owner) = input.owner_id
        && owner != order.owner_membership_id
    {
        let locked =
            work::lock_memberships(&tx, organisation, [order.owner_membership_id, owner]).await?;
        work::check_eligibility(&tx, &locked, owner, "own_work_orders").await?;
    }
    let mut update: work_order::ActiveModel = order.clone().into();
    use work_order::Column::*;
    work::set(&mut update, OwnerMembershipId, input.owner_id);
    work::set(&mut update, Title, input.title);
    work::set(&mut update, Description, input.description);
    work::set(&mut update, Priority, input.priority);
    work::set(&mut update, DueDate, input.due_date);
    let command = Activity::new(
        &tx,
        organisation,
        access.membership.id,
        repository::command_time(),
    );
    let previous_owner = order.owner_membership_id;
    let order = changes::update_order(command, order, update, "updated").await?;
    let visible = work::visible_orders(&access)
        .filter(Id.eq(order.id))
        .exists(&tx)
        .await?;
    let response = if visible {
        let today = clock::local_date(&ctx, &tx, organisation).await?;
        Json(views::order_detail(&tx, &order, today).await?).into_response()
    } else {
        StatusCode::NO_CONTENT.into_response()
    };
    let mut batch = Batch::default();
    if previous_owner != order.owner_membership_id {
        batch.add(
            EventType::WorkOrderOwnerChanged,
            order.id,
            &order,
            None,
            [Some(order.owner_membership_id)],
        );
    }
    let job = batch.prepare(command).await?;
    tx.commit().await?;
    jobs::notify(&ctx, job).await;
    Ok(response)
}

async fn transition(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Json<Value>> {
    let organisation = super::organisation_id(request.uri())?;
    let (tx, _, access) = super::begin_write(&ctx.db, organisation, &actor).await?;
    let order = work::lock_visible_order(&tx, &access, order_id(request.uri())?).await?;
    let body = wire::transition_json(request, |action| match action {
        "approve" => access.require("approve_work_orders"),
        "complete" => work::allowed(work::can_manage_order(&access, &order)),
        "sign_off" | "refuse_sign_off" => access.require("sign_off_work_orders"),
        "cancel" => access.require("manage_work_orders"),
        _ => Ok(()),
    })
    .await?;
    let input = TransitionInput::read(body, ORDER_ACTIONS)?;
    let mut selected = Vec::with_capacity(input.task_ids.len());
    for ids in input.task_ids.chunks(10_000) {
        selected.extend(
            work::visible_tasks(&access)
                .filter(task::Column::Id.is_in(ids.iter().copied()))
                .all(&tx)
                .await?,
        );
    }
    if selected.len() != input.task_ids.len() {
        return Err(Kind::NotFound.into());
    }
    repository::check_version(order.version, input.version)?;
    let project = work::lock_active_project(&tx, organisation, order.project_id).await?;
    let command = Activity::new(
        &tx,
        organisation,
        access.membership.id,
        repository::command_time(),
    );
    let mut update: work_order::ActiveModel = order.clone().into();
    let mut batch = Batch::default();
    let owner = Some(order.owner_membership_id);
    let (state, action) = match input.action.as_str() {
        "approve" => {
            work::lifecycle(order.state == "draft")?;
            let estimated = views::Totals::order(&tx, &order).await?.estimated()?;
            work::lifecycle(estimated > 0)?;
            changes::check_budget(command, &project, estimated).await?;
            if order.approved_at.is_none() {
                update.approved_at = Set(Some(command.at));
            }
            batch.add(
                EventType::WorkOrderApproved,
                order.id,
                &order,
                None,
                [owner],
            );
            ("approved", "approved")
        }
        "complete" => {
            work::lifecycle(order.state == "in_progress")?;
            let tasks = work::order_tasks(&order);
            work::lifecycle(
                !tasks
                    .clone()
                    .filter(task::Column::State.is_in(UNFINISHED_TASKS.iter().copied()))
                    .exists(&tx)
                    .await?
                    && tasks
                        .filter(task::Column::State.eq("done"))
                        .exists(&tx)
                        .await?,
            )?;
            let recipients = notifications::sign_off_members(command).await?;
            batch.add(
                EventType::WorkOrderCompleted,
                order.id,
                &order,
                None,
                recipients,
            );
            ("completed", "completed")
        }
        "sign_off" => {
            work::lifecycle(order.state == "completed")?;
            update.closed_at = Set(Some(command.at));
            batch.add(
                EventType::WorkOrderSignedOff,
                order.id,
                &order,
                None,
                [owner],
            );
            ("closed", "signed_off")
        }
        "refuse_sign_off" => {
            work::lifecycle(
                order.state == "completed"
                    && selected
                        .iter()
                        .all(|task| task.work_order_id == order.id && task.state == "done"),
            )?;
            work::lock_memberships(
                &tx,
                organisation,
                selected
                    .iter()
                    .filter_map(|task| task.assignee_membership_id),
            )
            .await?;
            for task in selected {
                batch.add(
                    EventType::TaskReopened,
                    task.id,
                    &order,
                    Some(&task),
                    [task.assignee_membership_id],
                );
                let mut update: task::ActiveModel = task.clone().into();
                update.state = Set("in_progress".into());
                update.scheduled_start = Set(None);
                update.scheduled_end = Set(None);
                update.actual_minutes = Set(None);
                update.last_reason = Set(input.reason.clone());
                changes::update_task(command, task, update, "reopened").await?;
            }
            update.last_reason = Set(input.reason);
            batch.add(
                EventType::WorkOrderSignOffRefused,
                order.id,
                &order,
                None,
                [owner],
            );
            ("in_progress", "refused_sign_off")
        }
        "cancel" => {
            work::require_open(&order)?;
            let unfinished = work::order_tasks(&order)
                .filter(task::Column::State.is_in(UNFINISHED_TASKS.iter().copied()))
                .all(&tx)
                .await?;
            work::lock_memberships(
                &tx,
                organisation,
                unfinished
                    .iter()
                    .filter_map(|task| task.assignee_membership_id),
            )
            .await?;
            batch.add(
                EventType::WorkOrderCancelled,
                order.id,
                &order,
                None,
                std::iter::once(owner)
                    .chain(unfinished.iter().map(|task| task.assignee_membership_id)),
            );
            for task in unfinished {
                let mut update: task::ActiveModel = task.clone().into();
                update.state = Set("cancelled".into());
                update.last_reason = Set(input.reason.clone());
                changes::update_task(command, task, update, "cancelled").await?;
            }
            update.last_reason = Set(input.reason);
            ("cancelled", "cancelled")
        }
        _ => unreachable!("validated work order action"),
    };
    update.state = Set(state.into());
    let order = changes::update_order(command, order, update, action).await?;
    let today = clock::local_date(&ctx, &tx, organisation).await?;
    let response = views::order_detail(&tx, &order, today).await?;
    let job = batch.prepare(command).await?;
    tx.commit().await?;
    jobs::notify(&ctx, job).await;
    Ok(Json(response))
}
