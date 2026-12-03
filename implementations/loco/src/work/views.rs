use std::collections::BTreeMap;

use chrono::NaiveDate;
use sea_orm::{
    ColumnTrait, DatabaseTransaction, EntityTrait, FromQueryResult, QueryFilter, QuerySelect,
    QueryTrait, sea_query::Expr,
};
use serde_json::{Value, json};

use super::{OPEN_ORDERS, ORDER_STATES, order_tasks, orders, task_ordering, visible_orders};
use crate::{
    directory::{self, MembershipAccess},
    models::{customer, membership, project, task, work_order},
    problem::{Problem, Result},
    responses::{instant, reference, versioned},
};

pub fn customer_values(record: &customer::Model) -> Value {
    json!({
        "name": record.name, "contactName": record.contact_name, "email": record.email,
        "phone": record.phone, "postalAddress": record.postal_address, "notes": record.notes,
        "state": record.state,
    })
}

pub fn customer(record: &customer::Model, detail: bool) -> Value {
    let body = if detail {
        customer_values(record)
    } else {
        json!({"name": record.name, "state": record.state})
    };
    versioned(
        record.id,
        record.version,
        record.created_at,
        record.updated_at,
        body,
    )
}

pub fn project_values(record: &project::Model) -> Value {
    json!({
        "name": record.name, "description": record.description, "customerId": record.customer_id.to_string(),
        "state": record.state, "budgetMinor": record.budget_minor.to_string(),
    })
}

pub fn project_summary(project: &project::Model, customer: &customer::Model) -> Value {
    versioned(
        project.id,
        project.version,
        project.created_at,
        project.updated_at,
        json!({
            "name": project.name, "state": project.state, "budgetMinor": project.budget_minor.to_string(),
            "customer": reference(customer.id, &customer.name),
        }),
    )
}

pub async fn project_detail(
    db: &DatabaseTransaction,
    project: &project::Model,
    customer: &customer::Model,
    access: &MembershipAccess,
) -> Result<Value> {
    #[derive(FromQueryResult)]
    struct StateCount {
        state: String,
        count: i64,
    }

    let visible = visible_orders(access).filter(work_order::Column::ProjectId.eq(project.id));
    let counts = visible
        .clone()
        .select_only()
        .column(work_order::Column::State)
        .expr_as(Expr::cust("COUNT(*)"), "count")
        .group_by(work_order::Column::State)
        .into_model::<StateCount>()
        .all(db)
        .await?;
    let mut by_state: BTreeMap<_, _> = ORDER_STATES
        .iter()
        .map(|state| (state.to_string(), 0))
        .collect();
    by_state.extend(counts.into_iter().map(|row| (row.state, row.count)));

    let totals = Totals::project(db, project, visible).await?;
    let committed = amount(&totals.estimated)?;
    let mut body = project_summary(project, customer);
    body["description"] = json!(project.description);
    body["committedMinor"] = json!(totals.estimated);
    body["actualValueMinor"] = json!(totals.actual);
    body["remainingMinor"] = json!((i128::from(project.budget_minor) - committed).to_string());
    body["progressPercent"] = json!(totals.progress());
    body["workOrderCountsByState"] = json!(by_state);
    body["workScope"] = json!(if access.allows("see_all_work") {
        "all"
    } else {
        "visible"
    });
    Ok(body)
}

pub fn order_values(order: &work_order::Model) -> Value {
    json!({
        "number": order.number, "projectId": order.project_id.to_string(),
        "title": order.title, "description": order.description, "priority": order.priority,
        "state": order.state, "dueDate": order.due_date, "ownerId": order.owner_membership_id.to_string(),
        "lastReason": order.last_reason, "closedAt": order.closed_at.map(instant),
    })
}

pub fn order_summary(
    order: &work_order::Model,
    project: &project::Model,
    owner: &Value,
    today: NaiveDate,
) -> Value {
    let overdue = OPEN_ORDERS.contains(&order.state.as_str())
        && order.due_date.is_some_and(|due| due < today);
    versioned(
        order.id,
        order.version,
        order.created_at,
        order.updated_at,
        json!({
            "number": order.number, "title": order.title, "priority": order.priority, "state": order.state,
            "dueDate": order.due_date, "overdue": overdue, "owner": owner,
            "project": reference(project.id, &project.name),
        }),
    )
}

pub async fn order_detail(
    db: &DatabaseTransaction,
    order: &work_order::Model,
    today: NaiveDate,
) -> Result<Value> {
    let (project, customer) = super::projects(order.organisation_id)
        .filter(project::Column::Id.eq(order.project_id))
        .find_also_related(customer::Entity)
        .one(db)
        .await?
        .ok_or_else(|| Problem::internal("resolve work order project"))?;
    let customer = customer.ok_or_else(|| Problem::internal("resolve project customer"))?;
    let totals = Totals::order(db, order).await?;
    let preview = task_ordering(order_tasks(order)).limit(10).all(db).await?;
    let people = membership_references(
        db,
        order.organisation_id,
        std::iter::once(order.owner_membership_id).chain(
            preview
                .iter()
                .filter_map(|task| task.assignee_membership_id),
        ),
    )
    .await?;
    let owner = membership_reference(&people, order.owner_membership_id)?;
    let preview = preview
        .iter()
        .map(|task| task_preview(task, &people))
        .collect::<Result<Vec<_>>>()?;

    let mut body = order_summary(order, &project, owner, today);
    body["project"]["customer"] = reference(customer.id, &customer.name);
    body["description"] = json!(order.description);
    body["lastReason"] = json!(order.last_reason);
    body["closedAt"] = json!(order.closed_at.map(instant));
    body["estimatedValueMinor"] = json!(totals.estimated);
    body["actualValueMinor"] = json!(totals.actual);
    body["progressPercent"] = json!(totals.progress());
    body["taskPreview"] = json!(preview);
    Ok(body)
}

pub fn task_values(task: &task::Model) -> Value {
    json!({
        "workOrderId": task.work_order_id.to_string(), "title": task.title, "description": task.description,
        "position": task.position, "estimatedMinutes": task.estimated_minutes, "actualMinutes": task.actual_minutes,
        "hourlyRateMinor": task.hourly_rate_minor.to_string(),
        "assigneeId": task.assignee_membership_id.map(|id| id.to_string()),
        "scheduledStart": task.scheduled_start.map(instant), "scheduledEnd": task.scheduled_end.map(instant),
        "lastReason": task.last_reason, "state": task.state,
    })
}

fn task_preview(task: &task::Model, people: &BTreeMap<i64, Value>) -> Result<Value> {
    let assignee = task
        .assignee_membership_id
        .map(|id| membership_reference(people, id))
        .transpose()?;
    Ok(json!({
        "id": task.id.to_string(), "title": task.title, "state": task.state,
        "position": task.position, "assignee": assignee,
    }))
}

pub fn task(task: &task::Model, people: &BTreeMap<i64, Value>) -> Result<Value> {
    let preview = task_preview(task, people)?;
    let mut fields = task_values(task);
    fields
        .as_object_mut()
        .expect("task fields")
        .remove("assigneeId");
    fields["assignee"] = preview["assignee"].clone();
    fields["estimatedValueMinor"] =
        json!(task_value(task.estimated_minutes, task.hourly_rate_minor).to_string());
    fields["actualValueMinor"] = json!(
        task.actual_minutes
            .map(|minutes| task_value(minutes, task.hourly_rate_minor).to_string())
    );
    Ok(versioned(
        task.id,
        task.version,
        task.created_at,
        task.updated_at,
        fields,
    ))
}

pub async fn task_detail(db: &DatabaseTransaction, record: &task::Model) -> Result<Value> {
    let people =
        membership_references(db, record.organisation_id, record.assignee_membership_id).await?;
    task(record, &people)
}

pub async fn membership_references(
    db: &DatabaseTransaction,
    organisation: i64,
    ids: impl IntoIterator<Item = i64>,
) -> Result<BTreeMap<i64, Value>> {
    #[derive(FromQueryResult)]
    struct MemberName {
        id: i64,
        name: String,
    }
    let ids: Vec<_> = ids.into_iter().collect();
    if ids.is_empty() {
        return Ok(BTreeMap::new());
    }
    let rows = directory::memberships(organisation)
        .filter(membership::Column::Id.is_in(ids))
        .inner_join(crate::models::user::Entity)
        .select_only()
        .column(membership::Column::Id)
        .column(crate::models::user::Column::Name)
        .into_model::<MemberName>()
        .all(db)
        .await?;
    Ok(rows
        .into_iter()
        .map(|row| (row.id, reference(row.id, &row.name)))
        .collect())
}

pub fn membership_reference(people: &BTreeMap<i64, Value>, id: i64) -> Result<&Value> {
    people
        .get(&id)
        .ok_or_else(|| Problem::internal("resolve work membership name"))
}

const ESTIMATED: &str = "(tasks.estimated_minutes::bigint * tasks.hourly_rate_minor + 30) / 60";
const ACTUAL: &str = "(tasks.actual_minutes::bigint * tasks.hourly_rate_minor + 30) / 60";

pub fn task_value(minutes: i32, rate: i64) -> i64 {
    (i64::from(minutes) * rate + 30) / 60
}

fn amount(text: &str) -> Result<i128> {
    text.parse()
        .map_err(|_| Problem::internal("decode aggregate minor amount"))
}

#[derive(FromQueryResult)]
pub struct Totals {
    estimated: String,
    actual: String,
    eligible: i64,
    done: i64,
}

impl Totals {
    async fn load(
        db: &DatabaseTransaction,
        tasks: sea_orm::Select<task::Entity>,
        ever_approved: bool,
    ) -> Result<Self> {
        let approved = if ever_approved {
            "work_orders.approved_at IS NOT NULL AND "
        } else {
            ""
        };
        let eligible = format!("{approved}tasks.state <> 'cancelled'");
        let done = format!("{approved}tasks.state = 'done'");
        tasks
            .select_only()
            .expr_as(
                Expr::cust(format!(
                    "COALESCE(SUM({ESTIMATED}) FILTER (WHERE {eligible}), 0)::text"
                )),
                "estimated",
            )
            .expr_as(
                Expr::cust(format!(
                    "COALESCE(SUM({ACTUAL}) FILTER (WHERE tasks.state = 'done'), 0)::text"
                )),
                "actual",
            )
            .expr_as(
                Expr::cust(format!("COUNT(*) FILTER (WHERE {eligible})")),
                "eligible",
            )
            .expr_as(
                Expr::cust(format!("COUNT(*) FILTER (WHERE {done})")),
                "done",
            )
            .into_model::<Self>()
            .one(db)
            .await?
            .ok_or_else(|| Problem::internal("read task totals"))
    }

    pub async fn order(db: &DatabaseTransaction, order: &work_order::Model) -> Result<Self> {
        Self::load(db, order_tasks(order), false).await
    }

    async fn project(
        db: &DatabaseTransaction,
        project: &project::Model,
        orders: sea_orm::Select<work_order::Entity>,
    ) -> Result<Self> {
        let tasks = task::Entity::find()
            .inner_join(work_order::Entity)
            .filter(task::Column::OrganisationId.eq(project.organisation_id))
            .filter(
                task::Column::WorkOrderId.in_subquery(
                    orders
                        .select_only()
                        .column(work_order::Column::Id)
                        .into_query(),
                ),
            );
        Self::load(db, tasks, true).await
    }

    pub fn estimated(&self) -> Result<i128> {
        amount(&self.estimated)
    }

    pub fn progress(&self) -> i64 {
        (100 * i128::from(self.done))
            .checked_div(i128::from(self.eligible))
            .unwrap_or(0) as i64
    }
}

pub async fn committed(db: &DatabaseTransaction, project: &project::Model) -> Result<i128> {
    let approved = orders(project.organisation_id)
        .filter(work_order::Column::ProjectId.eq(project.id))
        .filter(work_order::Column::ApprovedAt.is_not_null())
        .select_only()
        .column(work_order::Column::Id)
        .into_query();
    let value = task::Entity::find()
        .filter(task::Column::OrganisationId.eq(project.organisation_id))
        .filter(task::Column::WorkOrderId.in_subquery(approved))
        .filter(task::Column::State.ne("cancelled"))
        .select_only()
        .expr_as(
            Expr::cust(format!("COALESCE(SUM({ESTIMATED}), 0)::text")),
            "committed",
        )
        .into_tuple::<String>()
        .one(db)
        .await?
        .ok_or_else(|| Problem::internal("read project committed value"))?;
    amount(&value)
}
