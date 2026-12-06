use std::borrow::Cow;

use chrono::{NaiveDate, Utc};
use futures_util::TryStreamExt;
use object_store::aws::AmazonS3;
use sqlx::{FromRow, PgConnection, PgPool, QueryBuilder};
use tokio::{fs::File, io::AsyncWriteExt, time::Instant};

use super::{MEDIA_TYPE, Report};
use crate::{
    db,
    directory::Access,
    jobs::{self, MAX_ATTEMPTS},
    notifications, objects,
    problem::{Problem, Result},
    work,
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
const CSV_BUFFER: usize = 64 * 1024;

#[derive(FromRow)]
struct CsvRow {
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
    estimated_value: i64,
    actual_value: i64,
    currency: String,
}

fn text(value: &str) -> Cow<'_, str> {
    if value.starts_with(['=', '+', '-', '@', '\t', '\r']) {
        Cow::Owned(format!("'{value}"))
    } else {
        Cow::Borrowed(value)
    }
}

fn csv_writer() -> csv::Writer<Vec<u8>> {
    csv::WriterBuilder::new()
        .terminator(csv::Terminator::CRLF)
        .from_writer(Vec::with_capacity(CSV_BUFFER))
}

async fn flush(writer: csv::Writer<Vec<u8>>, file: &mut File) -> Result<u64> {
    let bytes = writer
        .into_inner()
        .map_err(|_| Problem::internal("finish CSV buffer"))?;
    file.write_all(&bytes)
        .await
        .map_err(|_| Problem::internal("write report spool"))?;
    Ok(bytes.len() as u64)
}

async fn write_csv(
    conn: &mut PgConnection,
    report: &Report,
    access: &Access,
    file: &mut File,
) -> Result<u64> {
    let mut query = QueryBuilder::new(concat!(
        "SELECT c.name AS customer_name, p.name AS project_name, w.number, w.title AS work_order_title,
            local.closed_date, t.title AS task_title, t.position, COALESCE(u.name, '') AS assignee_name,
            t.estimated_minutes, t.actual_minutes, ", work::estimated_value!(), " AS estimated_value, ",
            work::actual_value!(), " AS actual_value, o.currency
         FROM work_orders w JOIN organisations o ON o.id = w.organisation_id
         JOIN projects p ON p.organisation_id = w.organisation_id AND p.id = w.project_id
         JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
         JOIN tasks t ON t.organisation_id = w.organisation_id AND t.work_order_id = w.id AND t.state = 'done'
         LEFT JOIN memberships m ON m.organisation_id = t.organisation_id AND m.id = t.assignee_membership_id
         LEFT JOIN users u ON u.id = m.user_id
         CROSS JOIN LATERAL (SELECT timezone("));
    query
        .push_bind(report.time_zone.clone())
        .push(
            ", w.closed_at)::date AS closed_date) local
        WHERE w.state = 'closed' AND w.organisation_id = ",
        )
        .push_bind(report.organisation_id)
        .push(" AND local.closed_date BETWEEN ")
        .push_bind(report.from_date)
        .push(" AND ")
        .push_bind(report.to_date);
    if let Some(project) = report.project_id {
        query.push(" AND p.id = ").push_bind(project);
    }
    work::restrict_to_visible_orders(&mut query, access);
    query.push(" ORDER BY w.number, t.position, t.id::text COLLATE \"C\"");

    let mut writer = csv_writer();
    writer
        .write_record(HEADER)
        .map_err(|_| Problem::internal("write report header"))?;
    let mut bytes = 0;
    let mut rows = query.build_query_as::<CsvRow>().fetch(conn);
    while let Some(row) = rows.try_next().await? {
        writer
            .serialize((
                text(&row.customer_name),
                text(&row.project_name),
                row.number,
                text(&row.work_order_title),
                row.closed_date,
                text(&row.task_title),
                row.position,
                text(&row.assignee_name),
                row.estimated_minutes,
                row.actual_minutes,
                row.estimated_value,
                row.actual_value,
                row.currency,
            ))
            .map_err(|_| Problem::internal("encode report row"))?;
        if writer.get_ref().len() >= CSV_BUFFER {
            bytes += flush(writer, file).await?;
            writer = csv_writer();
        }
    }
    bytes += flush(writer, file).await?;
    file.flush()
        .await
        .map_err(|_| Problem::internal("flush report spool"))?;
    Ok(bytes)
}

pub enum Outcome {
    Ready(String),
    Ineligible,
    Exhausted,
}

pub async fn start(
    conn: &mut PgConnection,
    organisation: i64,
    id: i64,
) -> Result<Option<(Report, bool)>> {
    let mut report: Report =
        sqlx::query_as("SELECT * FROM reports WHERE organisation_id = $1 AND id = $2 FOR UPDATE")
            .bind(organisation)
            .bind(id)
            .fetch_one(&mut *conn)
            .await?;
    if matches!(report.state.as_str(), "ready" | "failed") {
        return Ok(None);
    }
    if report.attempt_number == MAX_ATTEMPTS {
        return Ok(Some((report, true)));
    }
    report.attempt_number = sqlx::query_scalar(
        "UPDATE reports SET state = 'running',
        attempt_number = attempt_number + 1, updated_at = clock_timestamp()
        WHERE organisation_id = $1 AND id = $2 RETURNING attempt_number",
    )
    .bind(organisation)
    .bind(id)
    .fetch_one(conn)
    .await?;
    Ok(Some((report, false)))
}

pub async fn generate(
    pool: &PgPool,
    store: &AmazonS3,
    report: &Report,
    deadline: Instant,
) -> Result<Outcome> {
    let mut tx = db::read_snapshot(pool).await?;
    jobs::bound_transaction(&mut tx, deadline).await?;
    let access = Access::for_membership(
        &mut tx,
        report.organisation_id,
        report.requester_membership_id,
    )
    .await?;
    let Some(access) = access.filter(|access| access.grants("see_reports")) else {
        tx.commit().await?;
        return Ok(Outcome::Ineligible);
    };
    let mut file = objects::spool().await?;
    let length = write_csv(&mut tx, report, &access, &mut file).await?;
    tx.commit().await?;
    let key = objects::key("reports")?;
    objects::put(store, &key, &mut file, length, MEDIA_TYPE).await?;
    Ok(Outcome::Ready(key))
}

pub async fn publish(conn: &mut PgConnection, report: &Report, outcome: Outcome) -> Result<()> {
    let (state, key, failure) = match outcome {
        Outcome::Ready(key) => ("ready", Some(key), None),
        Outcome::Ineligible => ("failed", None, Some("requester_ineligible")),
        Outcome::Exhausted => ("failed", None, Some("generation_failed")),
    };
    let at = Utc::now();
    let updated = sqlx::query("UPDATE reports SET state = $4, object_key = $5, failure_code = $6, finished_at = $7, updated_at = $7
        WHERE organisation_id = $1 AND id = $2 AND attempt_number = $3 AND state = 'running'")
        .bind(report.organisation_id).bind(report.record.id).bind(report.attempt_number)
        .bind(state).bind(key).bind(failure).bind(at).execute(&mut *conn).await?;
    if updated.rows_affected() == 1 {
        notifications::report_terminal(
            conn,
            report.organisation_id,
            report.record.id,
            report.requester_membership_id,
            at,
            state == "ready",
        )
        .await?;
    }
    Ok(())
}
