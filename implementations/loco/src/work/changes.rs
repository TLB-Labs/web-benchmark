use sea_orm::{
    ActiveModelTrait, ColumnTrait, ConnectionTrait, EntityTrait, QueryFilter, SelectExt, Set,
    Statement,
};

use super::{UNFINISHED_TASKS, inputs::Assignment, views};
use crate::{
    activity::Activity,
    models::{project, task, work_order},
    problem::{Kind, Problem, Result},
};

pub async fn next_number(command: Activity<'_>) -> Result<i64> {
    let row = command
        .db
        .query_one_raw(Statement::from_sql_and_values(
            command.db.get_database_backend(),
            "UPDATE work_order_counters SET last_number = last_number + 1, updated_at = $1
         WHERE organisation_id = $2 RETURNING last_number",
            [command.at.into(), command.organisation_id.into()],
        ))
        .await?
        .ok_or_else(|| Problem::internal("allocate work order number"))?;
    Ok(row.try_get("", "last_number")?)
}

pub async fn check_budget(
    command: Activity<'_>,
    project: &project::Model,
    delta: i128,
) -> Result<()> {
    if views::committed(command.db, project).await? + delta > i128::from(project.budget_minor) {
        return Err(Kind::BudgetExceeded.into());
    }
    Ok(())
}

pub async fn check_overlap(
    command: Activity<'_>,
    assignment: &Assignment,
    exclude: Option<i64>,
) -> Result<()> {
    let (Some(assignee), Some(start), Some(end)) =
        (assignment.assignee, assignment.start, assignment.end)
    else {
        return Ok(());
    };
    let mut conflicts = task::Entity::find()
        .filter(task::Column::OrganisationId.eq(command.organisation_id))
        .filter(task::Column::AssigneeMembershipId.eq(assignee))
        .filter(task::Column::State.is_in(UNFINISHED_TASKS.iter().copied()))
        .filter(task::Column::ScheduledStart.lt(end))
        .filter(task::Column::ScheduledEnd.gt(start));
    if let Some(id) = exclude {
        conflicts = conflicts.filter(task::Column::Id.ne(id));
    }
    if conflicts.exists(command.db).await? {
        return Err(Kind::ScheduleOverlap.into());
    }
    Ok(())
}

pub fn order_activity<'a>(command: Activity<'a>, order: &work_order::Model) -> Activity<'a> {
    command.with_ancestry("project", order.project_id, order.id)
}

pub fn task_activity<'a>(command: Activity<'a>, task: &task::Model) -> Activity<'a> {
    command.with_ancestry("work_order", task.work_order_id, task.work_order_id)
}

pub async fn advance_order(command: Activity<'_>, order: &work_order::Model) -> Result<()> {
    let mut update: work_order::ActiveModel = order.clone().into();
    update.version = Set(order.version + 1);
    update.updated_at = Set(command.at);
    update.update(command.db).await?;
    Ok(())
}

pub async fn update_order(
    command: Activity<'_>,
    current: work_order::Model,
    mut next: work_order::ActiveModel,
    action: &str,
) -> Result<work_order::Model> {
    if !next.is_changed() {
        return Ok(current);
    }
    next.version = Set(current.version + 1);
    next.updated_at = Set(command.at);
    let order = next.update(command.db).await?;
    order_activity(command, &order)
        .changed(
            "work_order",
            order.id,
            action,
            views::order_values(&current),
            views::order_values(&order),
        )
        .await?;
    Ok(order)
}

pub async fn update_task(
    command: Activity<'_>,
    current: task::Model,
    mut next: task::ActiveModel,
    action: &str,
) -> Result<task::Model> {
    next.version = Set(current.version + 1);
    next.updated_at = Set(command.at);
    let task = next.update(command.db).await?;
    task_activity(command, &task)
        .changed_including(
            "task",
            task.id,
            action,
            views::task_values(&current),
            views::task_values(&task),
            // The wire format truncates timestamps to milliseconds.
            |field| match field {
                "scheduledStart" => current.scheduled_start != task.scheduled_start,
                "scheduledEnd" => current.scheduled_end != task.scheduled_end,
                _ => false,
            },
        )
        .await?;
    Ok(task)
}
