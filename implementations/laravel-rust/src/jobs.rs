use std::{env, future::Future, path::Path, time::Duration};

use laravel::console::{Console, command};
use laravel::foundation::Host;
use laravel::queue::{self, Attempt, Queueable, job};
use laravel::task::Ticks;
use laravel::time::ToSpan;
use laravel::{Error, Result, db};
use serde_json::{Map, json};
use tokio::time::{Instant, timeout_at};

use crate::objects;
use crate::problem::Problem;
use crate::work::reports;

const QUEUES: [&str; 3] = ["notifications", "file-deletions", "reports"];

pub fn ticks(ticks: &mut Ticks, _: &laravel::config::Config) {
    ticks
        .every(1.seconds(), publish_ready)
        .name("worker-readiness")
        .immediately()
        .when(|host| matches!(host, Host::Worker { .. }));
    ticks
        .every(1.seconds(), reports::settle_failures)
        .name("settle-failed-reports")
        .immediately()
        .when(|host| matches!(host, Host::Worker { .. }));
}

async fn publish_ready() -> Result<()> {
    let Some(path) = env::var_os("WB_WORKER_READY_FILE") else {
        return Ok(());
    };
    let path = Path::new(&path);
    if tokio::fs::try_exists(path)
        .await
        .map_err(|_| Problem::Unavailable)?
    {
        return Ok(());
    }
    queue::manager()
        .sizes("database", QUEUES[0])
        .await
        .map_err(redact)?;
    objects::probe().await?;
    let directory = path.parent().ok_or(Problem::Unavailable)?;
    let ready = tempfile::Builder::new()
        .prefix(".worker-")
        .tempfile_in(directory)
        .map_err(|_| Problem::Unavailable)?;
    ready.persist(path).map_err(|_| Problem::Unavailable)?;
    Ok(())
}

#[command("queue:inspect")]
pub async fn inspect(console: &mut Console) -> Result<()> {
    let counts = db::transaction(async |_| {
        crate::directory::read_snapshot().await?;
        let failures: Vec<(String, i64, i64)> = db::query!(
            "SELECT queue, count(*), count(*) FILTER (WHERE queue = 'reports' AND NOT report_settled)
             FROM failed_jobs GROUP BY queue"
        ).select_as().await?;
        let mut counts = Map::new();
        for queue in QUEUES {
            let size = laravel::queue::manager()
                .sizes("database", queue)
                .await?
                .ok_or(Problem::Unavailable)?;
            let (terminal, settlement_pending) = failures
                .iter()
                .find(|(name, _, _)| name == queue)
                .map_or((0, 0), |(_, count, pending)| (*count, *pending as u64));
            counts.insert(
                queue.to_owned(),
                json!({
                    "queued": size.pending + settlement_pending, "running": size.reserved,
                    "scheduled_retries": size.delayed, "terminal_failures": terminal,
                }),
            );
        }
        Ok(counts)
    })
    .await
    .map_err(redact)?;
    console.line(serde_json::Value::Object(counts).to_string());
    Ok(())
}

#[derive(Queueable)]
pub struct DeleteStoredFile {
    pub key: String,
}

#[job(queue = "file-deletions", tries = 3, backoff = 2.seconds(), timeout = 125.seconds())]
impl DeleteStoredFile {
    async fn handle(self, attempt: &Attempt) -> Result<()> {
        let deadline = deadline();
        until(deadline, async {
            objects::delete(&self.key).await?;
            effect_committed(attempt).await
        })
        .await
        .map_err(redact)
    }
}

pub fn deadline() -> Instant {
    Instant::now() + Duration::from_secs(120)
}

pub async fn until<T>(deadline: Instant, work: impl Future<Output = Result<T>>) -> Result<T> {
    timeout_at(deadline, work)
        .await
        .map_err(|_| Problem::Unavailable.into())
        .and_then(|outcome| outcome)
}

pub async fn bound_transaction(deadline: Instant) -> Result<()> {
    let milliseconds = deadline
        .saturating_duration_since(Instant::now())
        .as_millis();
    Problem::Unavailable.require(milliseconds > 0)?;
    // Cancel a gated PostgreSQL transaction on the server even if dropping the client future
    // leaves its connection waiting for the original statement to return.
    let timeout = format!("{milliseconds}ms");
    db::query!("SELECT set_config('transaction_timeout', {timeout}, true)")
        .select()
        .await?;
    Ok(())
}

pub async fn effect_committed(attempt: &Attempt) -> Result<()> {
    let job_id = attempt.id().to_string();
    let number = i64::from(attempt.number());
    let affected = db::query!(
        "UPDATE jobs SET effect_committed = true
         WHERE payload::jsonb ->> 'id' = {job_id} AND attempts = {number}"
    )
    .update()
    .await?;
    Problem::Unavailable.require(affected == 1)
}

pub fn redact(error: Error) -> Error {
    tracing::warn!(
        error_type = error.type_name(),
        "Background work could not complete"
    );
    Problem::Unavailable.into()
}
