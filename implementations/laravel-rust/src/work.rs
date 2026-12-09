mod activity;
mod attachments;
mod comments;
mod customers;
mod dashboard;
mod notifications;
mod parents;
pub(crate) mod reports;
pub(crate) mod models;
mod orders;
mod projects;
mod reads;
mod tasks;

use std::future::Future;

use laravel::Result;
use laravel::auth::policy;
use laravel::axum::{extract::Request, http::Uri};
use laravel::db::{self, Builder};
use laravel::http::Response;
use laravel::model::Model;
use laravel::routing::Router;
use laravel::time::Timestamp;
use serde_json::Value;

use crate::directory::{
    Ancestry, Changes, Member, read_snapshot, record_with_ancestry, role_grants,
};
use crate::models::{Membership, User};
use crate::problem::{Problem, json_response};
use crate::wire::{self, Page};

use models::{Customer, Project, Task, WorkOrder};

pub fn routes(routes: &mut Router) {
    routes.get("/comments", comments::index);
    routes.post("/comments", comments::create);
    routes.patch("/comments/{commentId}", comments::patch);
    routes.delete("/comments/{commentId}", comments::delete);
    routes.get("/attachments", attachments::index);
    routes.post("/attachments", attachments::create);
    routes.get("/attachments/{attachmentId}", attachments::download);
    routes.delete("/attachments/{attachmentId}", attachments::delete);
    routes.get("/activity-log", activity::index);
    routes.get("/dashboard", dashboard::show);
    routes.get("/notifications", notifications::index);
    routes.patch("/notifications", notifications::mark_all);
    routes.patch("/notifications/{notificationId}", notifications::mark_one);
    routes.get("/reports", reports::index);
    routes.post("/reports", reports::create);
    routes.get("/reports/{reportId}", reports::show);
    routes.get("/reports/{reportId}/download", reports::download);
    routes.get("/customers", customers::index);
    routes.post("/customers", customers::create);
    routes.get("/customers/{customerId}", customers::show);
    routes.patch("/customers/{customerId}", customers::patch);
    routes.get("/projects", projects::index);
    routes.post("/projects", projects::create);
    routes.get("/projects/{projectId}", projects::show);
    routes.patch("/projects/{projectId}", projects::patch);
    routes.get("/work-orders", orders::index);
    routes.post("/work-orders", orders::create);
    routes.get("/work-orders/{workOrderId}", orders::show);
    routes.patch("/work-orders/{workOrderId}", orders::patch);
    routes.post("/work-orders/{workOrderId}/transitions", orders::transition);
    routes.get("/work-orders/{workOrderId}/tasks", tasks::index);
    routes.post("/work-orders/{workOrderId}/tasks", tasks::create);
    routes.get("/tasks/{taskId}", tasks::show);
    routes.patch("/tasks/{taskId}", tasks::patch);
    routes.delete("/tasks/{taskId}", tasks::delete);
    routes.post("/tasks/{taskId}/transitions", tasks::transition);
}

async fn read<F, Fut, T>(user: User, request: Request, handler: F) -> Result<T>
where
    F: FnOnce(Member, Request) -> Fut,
    Fut: Future<Output = Result<T>>,
{
    let organisation = wire::path_id(request.uri(), 2, "organisationId")?;
    db::transaction(async |_| {
        read_snapshot().await?;
        handler(Member::active(&user, organisation).await?, request).await
    })
    .await
}

async fn write<F, Fut, T>(user: User, request: Request, handler: F) -> Result<T>
where
    F: FnOnce(Member, Request) -> Fut,
    Fut: Future<Output = Result<T>>,
{
    let organisation = wire::path_id(request.uri(), 2, "organisationId")?;
    // Preflight active membership before taking the shared lock in the addressed organisation.
    Member::active_membership(&user, organisation).await?;
    db::transaction(async |_| {
        share_organisation(organisation).await?;
        handler(Member::active(&user, organisation).await?, request).await
    })
    .await
}

async fn share_organisation(organisation: i64) -> Result<()> {
    db::query!("SELECT id FROM organisations WHERE id = {organisation} FOR SHARE")
        .scalar::<i64>()
        .await?
        .ok_or(Problem::NotFound)?;
    Ok(())
}

struct WorkPolicy;

#[policy]
impl WorkPolicy {
    fn manage_customers(actor: &Member) -> bool {
        actor.allows("manage_customers")
    }

    fn manage_projects(actor: &Member) -> bool {
        actor.allows("manage_projects")
    }

    fn create_order(actor: &Member) -> bool {
        actor.allows("manage_work_orders")
    }

    fn manage_order(actor: &Member, order: &WorkOrder) -> bool {
        Self::can_manage_order(actor, order)
    }

    fn transition_order(actor: &Member, (order, action): (&WorkOrder, &str)) -> bool {
        match action {
            "approve" => actor.allows("approve_work_orders"),
            "complete" => Self::can_manage_order(actor, order),
            "sign_off" | "refuse_sign_off" => actor.allows("sign_off_work_orders"),
            "cancel" => actor.allows("manage_work_orders"),
            _ => false,
        }
    }

    fn transition_task(actor: &Member, (order, task, action): (&WorkOrder, &Task, &str)) -> bool {
        Self::can_manage_order(actor, order)
            || (action != "cancel" && task.assignee_membership_id == Some(actor.membership.id))
    }
}

impl WorkPolicy {
    fn can_manage_order(actor: &Member, order: &WorkOrder) -> bool {
        actor.allows("manage_work_orders") || order.owner_membership_id == actor.membership.id
    }
}

async fn required<M: Model<Key = i64>>(query: Builder<M>, id: i64) -> Result<M> {
    query
        .find(id)
        .await?
        .ok_or_else(|| Problem::NotFound.into())
}

fn visible_orders(actor: &Member) -> Builder<WorkOrder> {
    let organisation = actor.membership.organisation_id;
    let orders = WorkOrder::in_organisation(organisation);
    if actor.allows("see_all_work") {
        return orders;
    }
    let assigned = Task::in_organisation(organisation)
        .filter(Task::assignee_membership_id.eq(actor.membership.id))
        .select_column(Task::work_order_id);
    orders.filter(
        WorkOrder::owner_membership_id.eq(actor.membership.id) | WorkOrder::id.is_in(assigned),
    )
}

fn visible_projects(actor: &Member) -> Builder<Project> {
    let projects = Project::in_organisation(actor.membership.organisation_id);
    if actor.allows("see_all_work") {
        projects
    } else {
        projects
            .filter(Project::id.is_in(visible_orders(actor).select_column(WorkOrder::project_id)))
    }
}

fn visible_customers(actor: &Member) -> Builder<Customer> {
    let customers = Customer::in_organisation(actor.membership.organisation_id);
    if actor.allows("see_all_work") {
        customers
    } else {
        customers
            .filter(Customer::id.is_in(visible_projects(actor).select_column(Project::customer_id)))
    }
}

fn visible_tasks(actor: &Member) -> Builder<Task> {
    let tasks = Task::in_organisation(actor.membership.organisation_id);
    if actor.allows("see_all_work") {
        tasks
    } else {
        tasks.filter(Task::work_order_id.is_in(visible_orders(actor).select_column(WorkOrder::id)))
    }
}

async fn order_target(actor: &Member, uri: &Uri) -> Result<WorkOrder> {
    let id = wire::path_id(uri, 4, "workOrderId")?;
    required(visible_orders(actor), id).await
}

async fn task_target(actor: &Member, uri: &Uri) -> Result<(Task, WorkOrder)> {
    let id = wire::path_id(uri, 4, "taskId")?;
    let task = required(Task::in_organisation(actor.membership.organisation_id), id).await?;
    let order = required(visible_orders(actor), task.work_order_id).await?;
    Ok((task, order))
}

async fn lock_order(actor: &Member, id: i64) -> Result<WorkOrder> {
    let visible = visible_orders(actor);
    let order = required(visible.clone().lock_for_update(), id).await?;
    if !actor.allows("see_all_work") {
        Problem::NotFound.require(visible.filter(WorkOrder::id.eq(id)).exists().await?)?;
    }
    Ok(order)
}

async fn lock_order_target(actor: &Member, uri: &Uri) -> Result<WorkOrder> {
    lock_order(actor, wire::path_id(uri, 4, "workOrderId")?).await
}

async fn lock_task_order(actor: &Member, uri: &Uri) -> Result<(Task, WorkOrder)> {
    let id = wire::path_id(uri, 4, "taskId")?;
    let tasks = Task::in_organisation(actor.membership.organisation_id);
    let order_id = required(tasks.clone(), id).await?.work_order_id;
    let order = lock_order(actor, order_id).await?;
    Ok((required(tasks, id).await?, order))
}

async fn page<M: Model>(query: Builder<M>, page: &Page) -> Result<(Vec<M>, u64)> {
    let total = query.count().await?;
    let rows = query.offset(page.offset).limit(page.limit).get().await?;
    Ok((rows, total))
}

fn created(organisation: i64, collection: &str, id: i64, value: Value) -> Response {
    json_response(201, value).with_header(
        "location",
        format!("/organisations/{organisation}/{collection}/{id}"),
    )
}

fn differences(before: &Value, after: &Value) -> Changes {
    let mut changes = Changes::default();
    for (field, value) in before.as_object().expect("activity values are objects") {
        changes.field(field, value, &after[field]);
    }
    changes
}

async fn lock_active_project(organisation: i64, project_id: i64) -> Result<Project> {
    let project = required(
        Project::in_organisation(organisation).lock_for_update(),
        project_id,
    )
    .await?;
    let customer = required(Customer::in_organisation(organisation), project.customer_id).await?;
    Problem::Lifecycle.require(project.state == "active" && customer.state == "active")?;
    Ok(project)
}

async fn resolve_membership(organisation: i64, id: Option<i64>) -> Result<()> {
    if let Some(id) = id {
        required(Membership::in_organisation(organisation), id).await?;
    }
    Ok(())
}

async fn lock_memberships(
    organisation: i64,
    ids: impl IntoIterator<Item = Option<i64>>,
) -> Result<Vec<Membership>> {
    let ids: Vec<_> = ids.into_iter().flatten().collect();
    if ids.is_empty() {
        return Ok(Vec::new());
    }
    Membership::in_organisation(organisation)
        .filter(Membership::id.is_in(ids))
        .order_by(Membership::id.asc())
        .lock_for_update()
        .get()
        .await
}

async fn eligible(locked: &[Membership], id: i64, permission: &str) -> Result<()> {
    let member = locked
        .iter()
        .find(|member| member.id == id)
        .ok_or(Problem::NotFound)?;
    Problem::AssignmentIneligible.require(member.state == "active")?;
    let grants = role_grants(member.organisation_id, member.role_id).await?;
    Problem::AssignmentIneligible.require(grants.iter().any(|grant| grant == permission))
}

async fn order_activity(
    actor: &Member,
    order: &WorkOrder,
    action: &str,
    now: Timestamp,
    values: (Option<Value>, Option<Value>),
) -> Result<()> {
    record_with_ancestry(
        &actor.membership,
        action,
        ("work_order", order.id),
        now,
        values,
        Some(Ancestry {
            parent_type: "project",
            parent_id: order.project_id,
            work_order_id: Some(order.id),
        }),
    )
    .await
}

async fn task_activity(
    actor: &Member,
    task: &Task,
    action: &str,
    now: Timestamp,
    values: (Option<Value>, Option<Value>),
) -> Result<()> {
    record_with_ancestry(
        &actor.membership,
        action,
        ("task", task.id),
        now,
        values,
        Some(Ancestry {
            parent_type: "work_order",
            parent_id: task.work_order_id,
            work_order_id: Some(task.work_order_id),
        }),
    )
    .await
}
