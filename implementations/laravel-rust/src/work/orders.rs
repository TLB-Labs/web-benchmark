use laravel::Result;
use laravel::auth::{Authenticated, Authorizable};
use laravel::axum::extract::Request;
use laravel::db;
use laravel::http::Response;
use laravel::time::Timestamp;
use serde_json::Value;

use crate::clock::command_time;
use crate::directory::{Member, page_json};
use crate::models::Membership;
use crate::models::User;
use crate::problem::{Problem, empty, json_response};
use crate::wire::{
    self,
    work::{ORDER_ACTIONS, OrderInput, OrderPage, Transition, TransitionBody},
};

use super::customers::search_pattern;
use super::models::{
    Customer, OPEN_ORDER_STATES, Project, Task, UNFINISHED_TASK_STATES, WorkOrder,
};
use super::notifications::{Event, EventType, NotificationBatch};
use super::{
    WorkPolicy, created, differences, eligible, lock_active_project, lock_memberships,
    lock_order_target, order_activity, order_target, page, read, reads, required,
    resolve_membership, tasks, visible_orders, visible_projects, visible_tasks, write,
};

pub async fn index(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    read(user, request, |actor, request| async move {
        let filters = OrderPage::read(request.uri())?;
        let organisation = actor.membership.organisation_id;
        let today = reads::today(organisation).await?;
        let mut query = visible_orders(&actor);
        if !filters.include_archived {
            let active_customers = Customer::in_organisation(organisation)
                .filter(Customer::state.eq("active")).select_column(Customer::id);
            let active_projects = Project::in_organisation(organisation)
                .filter(Project::state.eq("active") & Project::customer_id.is_in(active_customers))
                .select_column(Project::id);
            query = query.filter(WorkOrder::project_id.is_in(active_projects));
        }
        if let Some(id) = filters.project_id { query = query.filter(WorkOrder::project_id.eq(id)); }
        if let Some(id) = filters.owner_id { query = query.filter(WorkOrder::owner_membership_id.eq(id)); }
        if let Some(state) = filters.state { query = query.filter(WorkOrder::state.eq(state)); }
        if let Some(priority) = filters.priority { query = query.filter(WorkOrder::priority.eq(priority)); }
        if let Some(id) = filters.assignee_id {
            let assigned = Task::in_organisation(organisation).filter(Task::assignee_membership_id.eq(id))
                .select_column(Task::work_order_id);
            query = query.filter(WorkOrder::id.is_in(assigned));
        }
        if let Some(overdue) = filters.overdue {
            let condition = WorkOrder::due_date.is_not_null() & WorkOrder::due_date.lt(today)
                & WorkOrder::state.is_in(OPEN_ORDER_STATES);
            query = query.filter(if overdue { condition } else { !condition });
        }
        if let Some(search) = filters.search {
            let pattern = search_pattern(&search);
            let matches = db::raw!(
                "translate(title, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') COLLATE \"C\" LIKE {pattern} ESCAPE '!'"
            );
            query = match wire::positive_id(&search).filter(|number| *number <= 9_007_199_254_740_991) {
                Some(number) => query.filter(matches | WorkOrder::number.eq(number)),
                None => query.filter(matches),
            };
        }
        let (rows, total) = page(query.order_by(WorkOrder::number.desc()), &filters.page).await?;
        let projects = reads::projects(organisation, rows.iter().map(|order| order.project_id)).await?;
        let owners = reads::member_names(organisation, rows.iter().map(|order| order.owner_membership_id)).await?;
        let items = rows.iter().map(|order| {
            let project = projects.get(&order.project_id).ok_or(Problem::Internal)?;
            let owner = owners.get(&order.owner_membership_id).ok_or(Problem::Internal)?;
            Ok(reads::order_summary(order, project, owner, today))
        }).collect::<Result<_>>()?;
        Ok(json_response(200, page_json(items, filters.page, total)))
    }).await
}

pub async fn show(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    read(user, request, |actor, request| async move {
        let order = order_target(&actor, request.uri()).await?;
        wire::no_query(request.uri())?;
        Ok(json_response(200, reads::order_detail(&order).await?))
    })
    .await
}

pub async fn create(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    write(user, request, |actor, request| async move {
        actor.authorize(WorkPolicy::create_order, ()).await?;
        let input = OrderInput::read(request, true).await?;
        let organisation = actor.membership.organisation_id;
        let project_id = input.project_id.unwrap();
        let owner = input.owner_id.unwrap();
        required(visible_projects(&actor), project_id).await?;
        resolve_membership(organisation, Some(owner)).await?;
        lock_active_project(organisation, project_id).await?;
        let members = lock_memberships(organisation, [Some(owner)]).await?;
        eligible(&members, owner, "own_work_orders").await?;

        let now = command_time();
        let number = db::query!(
            "UPDATE work_order_counters SET last_number = last_number + 1, updated_at = {now}
             WHERE organisation_id = {organisation} RETURNING last_number"
        )
        .use_write_connection()
        .scalar::<i64>()
        .await?
        .ok_or(Problem::Internal)?;
        let order = WorkOrder::create()
            .organisation_id(organisation)
            .project_id(project_id)
            .owner_membership_id(owner)
            .number(number)
            .title(input.title.unwrap())
            .description(input.description.flatten())
            .priority(input.priority.unwrap_or_else(|| "normal".into()))
            .due_date(input.due_date.flatten())
            .created_at(now)
            .updated_at(now)
            .await?;
        order_activity(&actor, &order, "created", now, (None, Some(order.values()))).await?;
        if !actor.allows("see_all_work") && owner != actor.membership.id {
            return Ok(empty(201));
        }
        Ok(created(
            organisation,
            "work-orders",
            order.id,
            reads::order_detail(&order).await?,
        ))
    })
    .await
}

pub async fn patch(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    write(user, request, |actor, request| async move {
        let mut order = lock_order_target(&actor, request.uri()).await?;
        actor.authorize(WorkPolicy::manage_order, &order).await?;
        let input = OrderInput::read(request, false).await?;
        let organisation = order.organisation_id;
        resolve_membership(organisation, input.owner_id).await?;
        Problem::StaleVersion.require(input.version == Some(order.version))?;
        lock_active_project(organisation, order.project_id).await?;
        Problem::Lifecycle.require(order.is_open())?;

        let before = order.values();
        let previous_owner = order.owner_membership_id;
        if let Some(title) = input.title {
            order.title = title;
        }
        if let Some(description) = input.description {
            order.description = description;
        }
        if let Some(priority) = input.priority {
            order.priority = priority;
        }
        if let Some(date) = input.due_date {
            order.due_date = date;
        }
        order.owner_membership_id = input.owner_id.unwrap_or(previous_owner);
        if order.owner_membership_id != previous_owner {
            let members = lock_memberships(
                organisation,
                [Some(previous_owner), Some(order.owner_membership_id)],
            )
            .await?;
            eligible(&members, order.owner_membership_id, "own_work_orders").await?;
        }
        let now = command_time();
        persist(&actor, &mut order, &before, "updated", now).await?;
        if order.owner_membership_id != previous_owner {
            let mut notifications = NotificationBatch::default();
            notifications.add(
                [order.owner_membership_id],
                Event::order(EventType::WorkOrderOwnerChanged, &order),
            );
            notifications.dispatch(&actor, now).await?;
        }
        if !visible_orders(&actor)
            .filter(WorkOrder::id.eq(order.id))
            .exists()
            .await?
        {
            return Ok(empty(204));
        }
        Ok(json_response(200, reads::order_detail(&order).await?))
    })
    .await
}

pub async fn transition(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    write(user, request, |actor, request| async move {
        let mut order = lock_order_target(&actor, request.uri()).await?;
        let body = TransitionBody::read(request).await;
        if let Some(action) = body.action(&ORDER_ACTIONS) {
            actor
                .authorize(WorkPolicy::transition_order, (&order, action))
                .await?;
        }
        let input = body.validate(true).await?;
        let selected = if input.task_ids.is_empty() {
            Vec::new()
        } else {
            let tasks = visible_tasks(&actor)
                .filter(Task::id.is_in(input.task_ids.clone()))
                .order_by(Task::id.asc())
                .get()
                .await?;
            Problem::NotFound.require(tasks.len() == input.task_ids.len())?;
            tasks
        };
        Problem::StaleVersion.require(order.version == input.version)?;
        let project = lock_active_project(order.organisation_id, order.project_id).await?;
        let before = order.values();
        let now = command_time();
        let mut notifications = NotificationBatch::default();
        let action = apply_transition(
            &actor,
            &mut order,
            &project,
            input,
            selected,
            now,
            &mut notifications,
        )
        .await?;
        persist(&actor, &mut order, &before, action, now).await?;
        notifications.dispatch(&actor, now).await?;
        Ok(json_response(200, reads::order_detail(&order).await?))
    })
    .await
}

async fn apply_transition(
    actor: &Member,
    order: &mut WorkOrder,
    project: &Project,
    input: Transition,
    selected: Vec<Task>,
    now: Timestamp,
    notifications: &mut NotificationBatch,
) -> Result<&'static str> {
    match input.action.as_str() {
        "approve" => {
            Problem::Lifecycle.require(order.state == "draft")?;
            let estimate = reads::estimated(Task::for_order(order)).await?;
            Problem::Lifecycle.require(estimate > 0)?;
            check_budget(project, estimate).await?;
            order.state = "approved".into();
            order.approved_at.get_or_insert(now);
            notifications.add(
                [order.owner_membership_id],
                Event::order(EventType::WorkOrderApproved, order),
            );
            Ok("approved")
        }
        "complete" => {
            Problem::Lifecycle.require(order.state == "in_progress")?;
            let tasks = Task::for_order(order);
            Problem::Lifecycle.require(
                !tasks
                    .clone()
                    .filter(Task::state.is_in(UNFINISHED_TASK_STATES))
                    .exists()
                    .await?
                    && tasks.filter(Task::state.eq("done")).exists().await?,
            )?;
            order.state = "completed".into();
            notifications.add(
                sign_off_members(order.organisation_id).await?,
                Event::order(EventType::WorkOrderCompleted, order),
            );
            Ok("completed")
        }
        "sign_off" => {
            Problem::Lifecycle.require(order.state == "completed")?;
            order.state = "closed".into();
            order.closed_at = Some(now);
            notifications.add(
                [order.owner_membership_id],
                Event::order(EventType::WorkOrderSignedOff, order),
            );
            Ok("signed_off")
        }
        "refuse_sign_off" => {
            Problem::Lifecycle.require(
                order.state == "completed"
                    && selected
                        .iter()
                        .all(|task| task.work_order_id == order.id && task.state == "done"),
            )?;
            lock_memberships(
                order.organisation_id,
                selected.iter().map(|task| task.assignee_membership_id),
            )
            .await?;
            for mut task in selected {
                let original = task.clone();
                task.state = "in_progress".into();
                task.scheduled_start = None;
                task.scheduled_end = None;
                task.actual_minutes = None;
                task.last_reason = input.reason.clone();
                tasks::persist(actor, &original, &mut task, "reopened", now).await?;
                notifications.add(
                    task.assignee_membership_id,
                    Event::task(EventType::TaskReopened, order, &task),
                );
            }
            notifications.add(
                [order.owner_membership_id],
                Event::order(EventType::WorkOrderSignOffRefused, order),
            );
            order.state = "in_progress".into();
            order.last_reason = input.reason;
            Ok("refused_sign_off")
        }
        "cancel" => {
            Problem::Lifecycle.require(order.is_open())?;
            let unfinished = Task::for_order(order)
                .filter(Task::state.is_in(UNFINISHED_TASK_STATES))
                .order_by(Task::id.asc())
                .get()
                .await?;
            lock_memberships(
                order.organisation_id,
                unfinished.iter().map(|task| task.assignee_membership_id),
            )
            .await?;
            let recipients = std::iter::once(order.owner_membership_id).chain(
                unfinished
                    .iter()
                    .filter_map(|task| task.assignee_membership_id),
            );
            notifications.add(
                recipients,
                Event::order(EventType::WorkOrderCancelled, order),
            );
            for mut task in unfinished {
                let original = task.clone();
                task.state = "cancelled".into();
                task.last_reason = input.reason.clone();
                tasks::persist(actor, &original, &mut task, "cancelled", now).await?;
            }
            order.state = "cancelled".into();
            order.last_reason = input.reason;
            Ok("cancelled")
        }
        _ => Err(Problem::Internal.into()),
    }
}

async fn sign_off_members(organisation: i64) -> Result<Vec<i64>> {
    let roles = db::table("role_permissions as grants")
        .join(
            "permissions as permissions",
            db::col("permissions.id").eq(db::col("grants.permission_id")),
        )
        .filter(
            db::col("grants.organisation_id").eq(organisation)
                & db::col("permissions.name").is_in(["see_all_work", "sign_off_work_orders"]),
        )
        .select(["grants.role_id"])
        .group_by([db::col("grants.role_id")])
        .having(db::raw!("COUNT(*) = 2"));
    let members = Membership::in_organisation(organisation)
        .filter(Membership::state.eq("active") & Membership::role_id.is_in(roles))
        .get()
        .await?;
    Ok(members.into_iter().map(|member| member.id).collect())
}

pub async fn check_budget(project: &Project, additional: i128) -> Result<()> {
    Problem::BudgetExceeded
        .require(reads::committed(project).await? + additional <= i128::from(project.budget_minor))
}

pub async fn advance(order: &WorkOrder, now: Timestamp) -> Result<()> {
    WorkOrder::in_organisation(order.organisation_id)
        .filter(WorkOrder::id.eq(order.id))
        .update()
        .version(order.version + 1)
        .updated_at(now)
        .await?;
    Ok(())
}

pub async fn persist(
    actor: &Member,
    order: &mut WorkOrder,
    before: &Value,
    action: &str,
    now: Timestamp,
) -> Result<()> {
    let changes = differences(before, &order.values());
    if changes.changed() {
        order.version += 1;
        order.updated_at = now;
        WorkOrder::in_organisation(order.organisation_id)
            .filter(WorkOrder::id.eq(order.id))
            .update()
            .title(&order.title)
            .description(&order.description)
            .priority(&order.priority)
            .due_date(order.due_date)
            .owner_membership_id(order.owner_membership_id)
            .state(&order.state)
            .last_reason(&order.last_reason)
            .approved_at(order.approved_at)
            .closed_at(order.closed_at)
            .version(order.version)
            .updated_at(now)
            .await?;
        order_activity(actor, order, action, now, changes.values()).await?;
    }
    Ok(())
}
