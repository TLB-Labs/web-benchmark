use futures_util::TryStreamExt;
use laravel::time::{Timestamp, tz::TimeZoneDatabase};
use laravel::{Result, db};
use tokio::io::{AsyncWrite, AsyncWriteExt};

use crate::directory::Member;
use crate::problem::Problem;

use super::Report;
use crate::work::models::Task;

const HEADER: &str = concat!(
    "customer_name,project_name,work_order_number,work_order_title,work_order_closed_date,",
    "task_title,task_position,assignee_name,estimated_minutes,actual_minutes,estimated_value_minor,actual_value_minor,currency\r\n",
);

#[derive(db::FromRow)]
struct Row {
    customer_name: String,
    project_name: String,
    number: i64,
    order_title: String,
    closed_at: Timestamp,
    task_title: String,
    position: i32,
    assignee_name: Option<String>,
    estimated_minutes: i32,
    actual_minutes: i32,
    hourly_rate_minor: i64,
}

pub async fn write(
    report: &Report,
    actor: &Member,
    currency: &str,
    output: &mut (impl AsyncWrite + Unpin),
) -> Result<()> {
    let zone = TimeZoneDatabase::bundled()
        .get(&report.time_zone)
        .map_err(|_| Problem::Internal)?;
    let organisation = report.organisation_id;
    let project = report.project_id;
    let membership = actor.membership.id;
    let all = actor.allows("see_all_work");
    let from = report.from_date;
    let to = report.to_date;
    // UTC bounds retain the closed-time index. The bundled time-zone database classifies
    // each candidate date exactly, including local midnight offset changes.
    let query = db::query!(
        "SELECT c.name AS customer_name, p.name AS project_name, w.number, w.title AS order_title,
                w.closed_at, t.title AS task_title, t.position, u.name AS assignee_name,
                t.estimated_minutes, t.actual_minutes, t.hourly_rate_minor
         FROM work_orders w
         JOIN projects p ON p.organisation_id = w.organisation_id AND p.id = w.project_id
         JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
         JOIN tasks t ON t.organisation_id = w.organisation_id AND t.work_order_id = w.id AND t.state = 'done'
         LEFT JOIN memberships m ON m.organisation_id = t.organisation_id AND m.id = t.assignee_membership_id
         LEFT JOIN users u ON u.id = m.user_id
         WHERE w.organisation_id = {organisation} AND w.state = 'closed'
           AND ({project}::bigint IS NULL OR w.project_id = {project})
           AND w.closed_at >= (({from}::date - 1)::timestamp AT TIME ZONE 'UTC')
           AND w.closed_at < (({to}::date + 2)::timestamp AT TIME ZONE 'UTC')
           AND ({all} OR w.owner_membership_id = {membership} OR EXISTS (
               SELECT 1 FROM tasks a WHERE a.organisation_id = w.organisation_id
               AND a.work_order_id = w.id AND a.assignee_membership_id = {membership}
           ))
         ORDER BY w.number, t.position, t.id::text COLLATE \"C\""
    );
    let mut rows = query.cursor_as::<Row>();
    output.write_all(HEADER.as_bytes()).await?;
    while let Some(row) = rows.try_next().await? {
        let closed = row.closed_at.to_zoned_datetime(zone.clone()).date();
        if !(from..=to).contains(&closed) {
            continue;
        }
        let fields = [
            cell(&row.customer_name),
            cell(&row.project_name),
            row.number.to_string(),
            cell(&row.order_title),
            closed.to_string(),
            cell(&row.task_title),
            row.position.to_string(),
            cell(row.assignee_name.as_deref().unwrap_or_default()),
            row.estimated_minutes.to_string(),
            row.actual_minutes.to_string(),
            Task::value(row.estimated_minutes, row.hourly_rate_minor).to_string(),
            Task::value(row.actual_minutes, row.hourly_rate_minor).to_string(),
            currency.to_owned(),
        ];
        let mut line = fields.join(",");
        line.push_str("\r\n");
        output.write_all(line.as_bytes()).await?;
    }
    Ok(())
}

fn cell(value: &str) -> String {
    let guarded = value.starts_with(['=', '+', '-', '@', '\t', '\r']);
    let quote = value.contains([',', '"', '\r', '\n']);
    let mut output = String::new();
    if quote {
        output.push('"');
    }
    if guarded {
        output.push('\'');
    }
    if quote {
        output.push_str(&value.replace('"', "\"\""));
        output.push('"');
    } else {
        output.push_str(value);
    }
    output
}
