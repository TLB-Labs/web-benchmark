pub mod changes;
pub mod inputs;
pub mod views;

use sea_orm::{
    ActiveModelTrait, ColumnTrait, Condition, ConnectionTrait, DatabaseTransaction, EntityTrait,
    QueryFilter, QueryOrder, QuerySelect, QueryTrait, Select, SelectExt,
    sea_query::{Expr, LockType, SelectStatement},
};

use crate::{
    directory::{self, MembershipAccess},
    models::{customer, membership, project, task, work_order},
    problem::{Kind, Problem, Result},
    wire::PageQuery,
};

pub const OPEN_ORDERS: &[&str] = &["draft", "approved", "in_progress"];
pub const ORDER_STATES: &[&str] = &[
    "draft",
    "approved",
    "in_progress",
    "completed",
    "closed",
    "cancelled",
];
pub const PRIORITIES: &[&str] = &["low", "normal", "high", "urgent"];
pub const UNFINISHED_TASKS: &[&str] = &["to_do", "in_progress", "blocked"];

pub fn customers(organisation: i64) -> Select<customer::Entity> {
    customer::Entity::find().filter(customer::Column::OrganisationId.eq(organisation))
}

pub fn projects(organisation: i64) -> Select<project::Entity> {
    project::Entity::find().filter(project::Column::OrganisationId.eq(organisation))
}

pub fn orders(organisation: i64) -> Select<work_order::Entity> {
    work_order::Entity::find().filter(work_order::Column::OrganisationId.eq(organisation))
}

fn tasks(organisation: i64) -> Select<task::Entity> {
    task::Entity::find().filter(task::Column::OrganisationId.eq(organisation))
}

pub fn order_tasks(order: &work_order::Model) -> Select<task::Entity> {
    tasks(order.organisation_id).filter(task::Column::WorkOrderId.eq(order.id))
}

pub fn assigned_order_ids(organisation: i64, assignee: i64) -> SelectStatement {
    tasks(organisation)
        .filter(task::Column::AssigneeMembershipId.eq(assignee))
        .select_only()
        .column(task::Column::WorkOrderId)
        .into_query()
}

pub fn visible_orders(access: &MembershipAccess) -> Select<work_order::Entity> {
    let actor = &access.membership;
    let query = orders(actor.organisation_id);
    if access.allows("see_all_work") {
        query
    } else {
        query.filter(
            Condition::any()
                .add(work_order::Column::OwnerMembershipId.eq(actor.id))
                .add(
                    work_order::Column::Id
                        .in_subquery(assigned_order_ids(actor.organisation_id, actor.id)),
                ),
        )
    }
}

pub fn visible_projects(access: &MembershipAccess) -> Select<project::Entity> {
    let query = projects(access.membership.organisation_id);
    if access.allows("see_all_work") {
        query
    } else {
        query.filter(
            project::Column::Id.in_subquery(
                visible_orders(access)
                    .select_only()
                    .column(work_order::Column::ProjectId)
                    .into_query(),
            ),
        )
    }
}

pub fn visible_customers(access: &MembershipAccess) -> Select<customer::Entity> {
    let query = customers(access.membership.organisation_id);
    if access.allows("see_all_work") {
        query
    } else {
        query.filter(
            customer::Column::Id.in_subquery(
                visible_projects(access)
                    .select_only()
                    .column(project::Column::CustomerId)
                    .into_query(),
            ),
        )
    }
}

pub fn visible_tasks(access: &MembershipAccess) -> Select<task::Entity> {
    let query = tasks(access.membership.organisation_id);
    if access.allows("see_all_work") {
        query
    } else {
        query.filter(
            task::Column::WorkOrderId.in_subquery(
                visible_orders(access)
                    .select_only()
                    .column(work_order::Column::Id)
                    .into_query(),
            ),
        )
    }
}

pub async fn visible_order(
    db: &DatabaseTransaction,
    access: &MembershipAccess,
    id: i64,
) -> Result<work_order::Model> {
    visible_orders(access)
        .filter(work_order::Column::Id.eq(id))
        .one(db)
        .await?
        .ok_or_else(|| Kind::NotFound.into())
}

pub async fn lock_visible_order(
    db: &DatabaseTransaction,
    access: &MembershipAccess,
    id: i64,
) -> Result<work_order::Model> {
    let visible = visible_orders(access).filter(work_order::Column::Id.eq(id));
    let order = visible
        .clone()
        .lock(LockType::NoKeyUpdate)
        .one(db)
        .await?
        .ok_or(Kind::NotFound)?;
    if !access.allows("see_all_work") && !visible.exists(db).await? {
        return Err(Kind::NotFound.into());
    }
    Ok(order)
}

pub async fn lock_task_order(
    db: &DatabaseTransaction,
    access: &MembershipAccess,
    id: i64,
) -> Result<(task::Model, work_order::Model)> {
    let order_id = visible_task(db, access, id).await?.work_order_id;
    let order = lock_visible_order(db, access, order_id).await?;
    Ok((visible_task(db, access, id).await?, order))
}

pub async fn visible_task(
    db: &DatabaseTransaction,
    access: &MembershipAccess,
    id: i64,
) -> Result<task::Model> {
    visible_tasks(access)
        .filter(task::Column::Id.eq(id))
        .one(db)
        .await?
        .ok_or_else(|| Kind::NotFound.into())
}

pub async fn task_order(db: &DatabaseTransaction, task: &task::Model) -> Result<work_order::Model> {
    orders(task.organisation_id)
        .filter(work_order::Column::Id.eq(task.work_order_id))
        .one(db)
        .await?
        .ok_or_else(|| Kind::NotFound.into())
}

pub fn active_project_ids(organisation: i64) -> SelectStatement {
    projects(organisation)
        .filter(project::Column::State.eq("active"))
        .filter(
            project::Column::CustomerId.in_subquery(
                customers(organisation)
                    .filter(customer::Column::State.eq("active"))
                    .select_only()
                    .column(customer::Column::Id)
                    .into_query(),
            ),
        )
        .select_only()
        .column(project::Column::Id)
        .into_query()
}

pub fn can_manage_order(access: &MembershipAccess, order: &work_order::Model) -> bool {
    access.allows("manage_work_orders") || order.owner_membership_id == access.membership.id
}

pub fn allowed(allowed: bool) -> Result<()> {
    allowed.then_some(()).ok_or_else(|| Kind::Forbidden.into())
}

pub fn lifecycle(allowed: bool) -> Result<()> {
    allowed
        .then_some(())
        .ok_or_else(|| Kind::LifecycleConflict.into())
}

pub fn require_open(order: &work_order::Model) -> Result<()> {
    lifecycle(OPEN_ORDERS.contains(&order.state.as_str()))
}

pub async fn lock_active_project(
    db: &DatabaseTransaction,
    organisation: i64,
    id: i64,
) -> Result<project::Model> {
    let project = projects(organisation)
        .filter(project::Column::Id.eq(id))
        .lock_exclusive()
        .one(db)
        .await?
        .ok_or(Kind::NotFound)?;
    require_active_project(db, &project).await?;
    Ok(project)
}

pub async fn require_active_project(
    db: &DatabaseTransaction,
    project: &project::Model,
) -> Result<()> {
    lifecycle(
        project.state == "active"
            && customers(project.organisation_id)
                .filter(customer::Column::Id.eq(project.customer_id))
                .filter(customer::Column::State.eq("active"))
                .exists(db)
                .await?,
    )
}

pub async fn resolve_membership(
    db: &DatabaseTransaction,
    organisation: i64,
    id: i64,
) -> Result<()> {
    if directory::memberships(organisation)
        .filter(membership::Column::Id.eq(id))
        .exists(db)
        .await?
    {
        Ok(())
    } else {
        Err(Kind::NotFound.into())
    }
}

pub async fn lock_memberships(
    db: &DatabaseTransaction,
    organisation: i64,
    ids: impl IntoIterator<Item = i64>,
) -> Result<Vec<membership::Model>> {
    let mut ids: Vec<_> = ids.into_iter().collect();
    ids.sort_unstable();
    ids.dedup();
    let mut members = Vec::with_capacity(ids.len());
    for ids in ids.chunks(10_000) {
        members.extend(
            directory::memberships(organisation)
                .filter(membership::Column::Id.is_in(ids.iter().copied()))
                .order_by_asc(membership::Column::Id)
                .lock_exclusive()
                .all(db)
                .await?,
        );
    }
    Ok(members)
}

pub async fn check_eligibility(
    db: &DatabaseTransaction,
    locked: &[membership::Model],
    id: i64,
    grant: &str,
) -> Result<()> {
    let member = locked
        .iter()
        .find(|member| member.id == id)
        .ok_or(Kind::NotFound)?;
    if member.state == "active"
        && directory::grants(db, member.organisation_id, member.role_id)
            .await?
            .iter()
            .any(|name| name == grant)
    {
        Ok(())
    } else {
        Err(Kind::AssignmentIneligible.into())
    }
}

pub fn literal_substring(column: impl ColumnTrait, search: &str) -> Expr {
    let search = search.trim_matches(' ').to_ascii_lowercase();
    let mut pattern = String::from("%");
    for ch in search.chars() {
        if matches!(ch, '%' | '_' | '\\') {
            pattern.push('\\');
        }
        pattern.push(ch);
    }
    pattern.push('%');
    Expr::cust_with_exprs(
        r#"translate($1, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') COLLATE "C" LIKE $2"#,
        [column.into_expr(), Expr::value(pattern)],
    )
}

pub fn task_ordering(query: Select<task::Entity>) -> Select<task::Entity> {
    query
        .order_by_asc(task::Column::Position)
        .order_by_asc(Expr::cust(r#"tasks.id::text COLLATE "C""#))
}

pub async fn count_page<E: EntityTrait>(
    db: &impl ConnectionTrait,
    query: Select<E>,
    page: &PageQuery,
) -> Result<(Select<E>, i64)> {
    let total = query
        .clone()
        .select_only()
        .expr_as(Expr::cust("COUNT(*)"), "total")
        .into_tuple::<i64>()
        .one(db)
        .await?
        .ok_or_else(|| Problem::internal("read page total"))?;
    Ok((
        query.offset(page.offset as u64).limit(page.limit as u64),
        total,
    ))
}

pub fn set<M: ActiveModelTrait, T: Into<sea_orm::Value>>(
    record: &mut M,
    column: <M::Entity as EntityTrait>::Column,
    value: Option<T>,
) {
    if let Some(value) = value {
        record.set_if_not_equals(column, value.into());
    }
}
