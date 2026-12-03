use std::borrow::Cow;

use chrono::NaiveDate;
use futures_util::TryStreamExt;
use sea_orm::{DatabaseTransaction, FromQueryResult, Statement, StreamTrait};
use tokio::{fs::File, io::AsyncWriteExt};

use crate::{
    directory::MembershipAccess,
    models::report,
    problem::{Problem, Result},
    work::views,
};

const HEADER: [&str; 13] = [
    "customer_name",
    "project_name",
    "work_order_number",
    "work_order_title",
    "work_order_closed_date",
    "task_title",
    "task_position",
    "assignee_name",
    "estimated_minutes",
    "actual_minutes",
    "estimated_value_minor",
    "actual_value_minor",
    "currency",
];
const BUFFER_SIZE: usize = 64 * 1024;

#[derive(FromQueryResult)]
struct Row {
    customer_name: String,
    project_name: String,
    number: i64,
    work_order_title: String,
    closed_date: NaiveDate,
    task_title: String,
    position: i32,
    assignee_name: String,
    estimated_minutes: i32,
    actual_minutes: i32,
    hourly_rate_minor: i64,
    currency: String,
}

fn text(value: &str) -> Cow<'_, str> {
    if value.starts_with(['=', '+', '-', '@', '\t', '\r']) {
        Cow::Owned(format!("'{value}"))
    } else {
        Cow::Borrowed(value)
    }
}

fn writer() -> csv::Writer<Vec<u8>> {
    csv::WriterBuilder::new()
        .terminator(csv::Terminator::CRLF)
        .from_writer(Vec::with_capacity(BUFFER_SIZE))
}

async fn flush(writer: csv::Writer<Vec<u8>>, file: &mut File) -> Result<()> {
    let bytes = writer
        .into_inner()
        .map_err(|_| Problem::internal("flush CSV buffer"))?;
    file.write_all(&bytes)
        .await
        .map_err(|_| Problem::internal("write report spool"))
}

pub async fn write(
    tx: &DatabaseTransaction,
    row: &report::Model,
    access: &MembershipAccess,
    file: &mut File,
) -> Result<()> {
    let query = Statement::from_sql_and_values(
        tx.get_database_backend(),
        r#"SELECT c.name AS customer_name, p.name AS project_name, w.number,
            w.title AS work_order_title, local.closed_date, t.title AS task_title, t.position,
            COALESCE(u.name, '') AS assignee_name, t.estimated_minutes, t.actual_minutes,
            t.hourly_rate_minor, o.currency
        FROM work_orders w
        JOIN organisations o ON o.id = w.organisation_id
        JOIN projects p ON p.organisation_id = w.organisation_id AND p.id = w.project_id
        JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
        JOIN tasks t ON t.organisation_id = w.organisation_id AND t.work_order_id = w.id AND t.state = 'done'
        LEFT JOIN memberships m ON m.organisation_id = t.organisation_id AND m.id = t.assignee_membership_id
        LEFT JOIN users u ON u.id = m.user_id
        CROSS JOIN LATERAL (SELECT timezone($1, w.closed_at)::date AS closed_date) local
        WHERE w.organisation_id = $2 AND w.state = 'closed' AND local.closed_date BETWEEN $3 AND $4
          AND ($5::bigint IS NULL OR w.project_id = $5)
          AND ($6 OR w.owner_membership_id = $7 OR EXISTS (
              SELECT 1 FROM tasks assigned
              WHERE assigned.organisation_id = w.organisation_id AND assigned.work_order_id = w.id
                AND assigned.assignee_membership_id = $7
          ))
        ORDER BY w.number, t.position, t.id::text COLLATE "C""#,
        [
            row.time_zone.clone().into(),
            row.organisation_id.into(),
            row.from_date.into(),
            row.to_date.into(),
            row.project_id.into(),
            access.allows("see_all_work").into(),
            access.membership.id.into(),
        ],
    );
    let mut output = writer();
    output
        .write_record(HEADER)
        .map_err(|_| Problem::internal("encode report header"))?;
    let mut rows = tx.stream_raw(query).await?;
    while let Some(record) = rows.try_next().await? {
        let record = Row::from_query_result(&record, "")?;
        output
            .serialize((
                text(&record.customer_name),
                text(&record.project_name),
                record.number,
                text(&record.work_order_title),
                record.closed_date,
                text(&record.task_title),
                record.position,
                text(&record.assignee_name),
                record.estimated_minutes,
                record.actual_minutes,
                views::task_value(record.estimated_minutes, record.hourly_rate_minor),
                views::task_value(record.actual_minutes, record.hourly_rate_minor),
                record.currency,
            ))
            .map_err(|_| Problem::internal("encode report row"))?;
        if output.get_ref().len() >= BUFFER_SIZE {
            flush(output, file).await?;
            output = writer();
        }
    }
    flush(output, file).await?;
    file.flush()
        .await
        .map_err(|_| Problem::internal("flush report spool"))
}
