use std::collections::HashMap;

use laravel::Result;
use laravel::db::{self, Builder, col};
use laravel::time::{Timestamp, civil::Date, tz::TimeZoneDatabase};
use serde_json::{Value, json};

use crate::clock::{business_now, instant, schedule_instant};
use crate::directory::{Member, reference};
use crate::models::Organisation;
use crate::problem::Problem;

use super::models::{Customer, ORDER_STATES, Project, Task, WorkOrder};
use super::{required, visible_orders};

fn fields(id: i64, version: i32, created: Timestamp, updated: Timestamp) -> Value {
    json!({
        "id": id.to_string(), "version": version, "createdAt": instant(created),
        "updatedAt": instant(updated),
    })
}

fn extend(value: &mut Value, fields: Value) {
    let Value::Object(fields) = fields else {
        unreachable!("response fields must be an object")
    };
    value.as_object_mut().unwrap().extend(fields);
}

pub fn customer_summary(customer: &Customer) -> Value {
    let mut value = fields(
        customer.id,
        customer.version,
        customer.created_at,
        customer.updated_at,
    );
    extend(
        &mut value,
        json!({"name": customer.name, "state": customer.state}),
    );
    value
}

pub fn customer_detail(customer: &Customer) -> Value {
    let mut value = fields(
        customer.id,
        customer.version,
        customer.created_at,
        customer.updated_at,
    );
    extend(&mut value, customer.values());
    value
}

pub async fn customers(
    organisation: i64,
    ids: impl IntoIterator<Item = i64>,
) -> Result<HashMap<i64, Customer>> {
    let ids: Vec<_> = ids.into_iter().collect();
    if ids.is_empty() {
        return Ok(HashMap::new());
    }
    Ok(Customer::in_organisation(organisation)
        .filter(Customer::id.is_in(ids))
        .get()
        .await?
        .into_iter()
        .map(|customer| (customer.id, customer))
        .collect())
}

pub async fn projects(
    organisation: i64,
    ids: impl IntoIterator<Item = i64>,
) -> Result<HashMap<i64, Project>> {
    let ids: Vec<_> = ids.into_iter().collect();
    if ids.is_empty() {
        return Ok(HashMap::new());
    }
    Ok(Project::in_organisation(organisation)
        .filter(Project::id.is_in(ids))
        .get()
        .await?
        .into_iter()
        .map(|project| (project.id, project))
        .collect())
}

pub fn project_summary(project: &Project, customer: &Customer) -> Value {
    let mut value = fields(
        project.id,
        project.version,
        project.created_at,
        project.updated_at,
    );
    extend(
        &mut value,
        json!({
            "name": project.name, "state": project.state, "budgetMinor": project.budget_minor.to_string(),
            "customer": reference(customer.id, &customer.name),
        }),
    );
    value
}

pub async fn project_detail(
    project: &Project,
    customer: &Customer,
    actor: &Member,
) -> Result<Value> {
    let orders = visible_orders(actor).filter(WorkOrder::project_id.eq(project.id));

    #[derive(db::FromRow)]
    struct Count {
        state: String,
        total: i64,
    }
    let counts: Vec<Count> = orders
        .clone()
        .select_column(WorkOrder::state)
        .add_select([db::raw!("COUNT(*) AS total")])
        .group_by([WorkOrder::state])
        .get()
        .await?;
    let mut states: HashMap<String, i64> = ORDER_STATES.map(|state| (state.to_owned(), 0)).into();
    states.extend(counts.into_iter().map(|row| (row.state, row.total)));

    let totals = totals(
        db::table("tasks").filter(
            col("tasks.organisation_id").eq(project.organisation_id)
                & col("tasks.work_order_id").is_in(orders.select_column(WorkOrder::id)),
        ),
        true,
    )
    .await?;
    let committed = totals.estimated_value()?;

    let mut value = project_summary(project, customer);
    extend(
        &mut value,
        json!({
            "description": project.description, "committedMinor": totals.estimated,
            "actualValueMinor": totals.actual, "remainingMinor": (i128::from(project.budget_minor) - committed).to_string(),
            "workOrderCountsByState": states, "progressPercent": totals.progress(),
            "workScope": if actor.allows("see_all_work") { "all" } else { "visible" },
        }),
    );
    Ok(value)
}

pub async fn committed(project: &Project) -> Result<i128> {
    let approved = WorkOrder::in_organisation(project.organisation_id)
        .filter(WorkOrder::project_id.eq(project.id) & !WorkOrder::approved_at.is_null())
        .select_column(WorkOrder::id);
    estimated(
        Task::in_organisation(project.organisation_id).filter(Task::work_order_id.is_in(approved)),
    )
    .await
}

pub async fn estimated(query: Builder<Task>) -> Result<i128> {
    #[derive(db::FromRow)]
    struct Estimate {
        total: String,
    }
    let total: Estimate = query
        .filter(Task::state.ne("cancelled"))
        .select_column(db::raw!(
            "COALESCE(SUM((estimated_minutes * hourly_rate_minor + 30) / 60), 0)::text AS total"
        ))
        .sole()
        .await?;
    total.total.parse().map_err(|_| Problem::Internal.into())
}

pub async fn today(organisation: i64) -> Result<Date> {
    let organisation = required(Organisation::query(), organisation).await?;
    let zone = TimeZoneDatabase::bundled()
        .get(&organisation.time_zone)
        .map_err(|_| Problem::Internal)?;
    Ok(business_now().to_zoned_datetime(zone).date())
}

pub async fn member_names(
    organisation: i64,
    ids: impl IntoIterator<Item = i64>,
) -> Result<HashMap<i64, String>> {
    let ids: Vec<_> = ids.into_iter().collect();
    if ids.is_empty() {
        return Ok(HashMap::new());
    }
    #[derive(db::FromRow)]
    struct Name {
        id: i64,
        name: String,
    }
    let rows: Vec<Name> = db::table("memberships")
        .join("users", col("memberships.user_id").eq(col("users.id")))
        .filter(
            col("memberships.organisation_id").eq(organisation) & col("memberships.id").is_in(ids),
        )
        .select(["memberships.id", "users.name"])
        .get()
        .await?;
    Ok(rows.into_iter().map(|row| (row.id, row.name)).collect())
}

pub fn order_summary(order: &WorkOrder, project: &Project, owner: &str, today: Date) -> Value {
    let mut value = fields(order.id, order.version, order.created_at, order.updated_at);
    extend(
        &mut value,
        json!({
            "number": order.number, "title": order.title, "state": order.state, "priority": order.priority,
            "dueDate": order.due_date, "overdue": order.is_open() && order.due_date.is_some_and(|due| due < today),
            "owner": reference(order.owner_membership_id, owner), "project": reference(project.id, &project.name),
        }),
    );
    value
}

pub async fn order_detail(order: &WorkOrder) -> Result<Value> {
    let organisation = order.organisation_id;
    let today = today(organisation).await?;
    let project = required(Project::in_organisation(organisation), order.project_id).await?;
    let customer = required(Customer::in_organisation(organisation), project.customer_id).await?;
    let totals = totals(
        db::table("tasks").filter(
            col("tasks.organisation_id").eq(organisation) & col("tasks.work_order_id").eq(order.id),
        ),
        false,
    )
    .await?;
    let preview = task_order(Task::for_order(order)).limit(10).get().await?;
    let names = member_names(
        organisation,
        std::iter::once(order.owner_membership_id).chain(
            preview
                .iter()
                .filter_map(|task| task.assignee_membership_id),
        ),
    )
    .await?;
    let owner = names
        .get(&order.owner_membership_id)
        .ok_or(Problem::Internal)?;
    let tasks: Vec<_> = preview
        .iter()
        .map(|task| task_preview(task, &names))
        .collect::<Result<_>>()?;

    let mut value = order_summary(order, &project, owner, today);
    value["project"]["customer"] = reference(customer.id, &customer.name);
    extend(
        &mut value,
        json!({
            "description": order.description, "lastReason": order.last_reason, "closedAt": order.closed_at.map(instant),
            "estimatedValueMinor": totals.estimated, "actualValueMinor": totals.actual,
            "progressPercent": totals.progress(), "taskPreview": tasks,
        }),
    );
    Ok(value)
}

pub fn task_order(query: Builder<Task>) -> Builder<Task> {
    query
        .order_by(Task::position.asc())
        .order_by(db::raw!("id::text COLLATE \"C\"").asc())
}

fn task_preview(task: &Task, names: &HashMap<i64, String>) -> Result<Value> {
    let assignee = task
        .assignee_membership_id
        .map(|id| {
            names
                .get(&id)
                .map(|name| reference(id, name))
                .ok_or(Problem::Internal)
        })
        .transpose()?;
    Ok(json!({
        "id": task.id.to_string(), "title": task.title, "state": task.state,
        "position": task.position, "assignee": assignee,
    }))
}

pub fn task_detail(task: &Task, names: &HashMap<i64, String>) -> Result<Value> {
    let mut value = task_preview(task, names)?;
    extend(
        &mut value,
        fields(task.id, task.version, task.created_at, task.updated_at),
    );
    extend(
        &mut value,
        json!({
            "workOrderId": task.work_order_id.to_string(), "description": task.description,
            "estimatedMinutes": task.estimated_minutes, "actualMinutes": task.actual_minutes,
            "hourlyRateMinor": task.hourly_rate_minor.to_string(),
            "scheduledStart": task.scheduled_start.map(schedule_instant), "scheduledEnd": task.scheduled_end.map(schedule_instant),
            "lastReason": task.last_reason, "estimatedValueMinor": task.estimated_value().to_string(),
            "actualValueMinor": task.actual_minutes.map(|minutes| Task::value(minutes, task.hourly_rate_minor).to_string()),
        }),
    );
    Ok(value)
}

#[derive(db::FromRow)]
struct Totals {
    estimated: String,
    actual: String,
    eligible: i64,
    done: i64,
}

impl Totals {
    fn estimated_value(&self) -> Result<i128> {
        self.estimated.parse().map_err(|_| Problem::Internal.into())
    }

    fn progress(&self) -> i128 {
        if self.eligible == 0 {
            0
        } else {
            100 * i128::from(self.done) / i128::from(self.eligible)
        }
    }
}

async fn totals(query: Builder, approved_only: bool) -> Result<Totals> {
    query.join("work_orders", col("work_orders.id").eq(col("tasks.work_order_id"))
        & col("work_orders.organisation_id").eq(col("tasks.organisation_id"))).select([
        db::raw!("COALESCE(SUM((tasks.estimated_minutes * tasks.hourly_rate_minor + 30) / 60)
                  FILTER (WHERE tasks.state <> 'cancelled' AND (NOT {approved_only} OR work_orders.approved_at IS NOT NULL)), 0)::text AS estimated"),
        db::raw!("COALESCE(SUM((tasks.actual_minutes * tasks.hourly_rate_minor + 30) / 60)
                  FILTER (WHERE tasks.state = 'done'), 0)::text AS actual"),
        db::raw!("COUNT(*) FILTER (WHERE tasks.state <> 'cancelled' AND (NOT {approved_only} OR work_orders.approved_at IS NOT NULL)) AS eligible"),
        db::raw!("COUNT(*) FILTER (WHERE tasks.state = 'done' AND (NOT {approved_only} OR work_orders.approved_at IS NOT NULL)) AS done"),
    ]).sole().await
}
