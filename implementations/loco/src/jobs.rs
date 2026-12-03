use std::{env, path::PathBuf, time::Duration};

use loco_rs::{
    Error,
    app::AppContext,
    bgworker::{BackgroundWorker, Queue},
};
use sea_orm::{
    ConnectionTrait, DatabaseConnection, DatabaseTransaction, Statement, TransactionTrait,
};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use tokio::time::{Instant, timeout_at};

use crate::{
    notifications::Delivery,
    objects,
    problem::{Problem, Result},
    reports::{self, ReportJob},
};

pub const ATTEMPT_LIMIT: Duration = Duration::from_secs(120);
pub const MAX_ATTEMPTS: i32 = 3;
const RETRY_BACKOFF: Duration = Duration::from_secs(2);
const QUEUES: [&str; 3] = ["notifications", "file-deletions", "reports"];

pub async fn register(ctx: &AppContext, queue: &Queue) -> loco_rs::Result<()> {
    queue.register(NotificationWorker::build(ctx)).await?;
    queue.register(FileDeletionWorker::build(ctx)).await?;
    queue.register(ReportWorker::build(ctx)).await
}

pub async fn run(ctx: &AppContext) -> loco_rs::Result<()> {
    let queue = ctx
        .queue_provider
        .as_ref()
        .ok_or_else(|| Error::string("PostgreSQL queue required"))?;
    let path = env::var_os("WB_WORKER_READY_FILE")
        .map(PathBuf::from)
        .ok_or_else(|| Error::string("Worker ready file required"))?;
    queue.ping().await?;
    ctx.db.ping().await?;
    #[cfg(unix)]
    let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    let pending = path.with_extension("tmp");
    tokio::fs::write(&pending, b"ready\n").await?;
    tokio::fs::rename(&pending, &path).await?;

    let work = queue.run(Vec::new());
    tokio::pin!(work);
    #[cfg(unix)]
    let shutdown = async {
        tokio::select! {
            _ = term.recv() => {}
            _ = tokio::signal::ctrl_c() => {}
        }
    };
    #[cfg(not(unix))]
    let shutdown = loco_rs::boot::shutdown_signal();
    tokio::select! {
        biased;
        _ = shutdown => {
            queue.shutdown()?;
            if tokio::fs::remove_file(&path).await.is_err() {
                tracing::warn!("Could not remove worker ready file");
            }
            work.await
        }
        result = &mut work => result,
    }
}

pub async fn inspect(db: &DatabaseConnection) -> Result<()> {
    let rows = db
        .query_all_raw(Statement::from_string(
            db.get_database_backend(),
            r"
        SELECT name,
            count(*) FILTER (WHERE status = 'queued' AND run_at <= now()) AS queued,
            count(*) FILTER (WHERE status = 'processing') AS running,
            count(*) FILTER (WHERE status = 'queued' AND run_at > now()) AS scheduled_retries,
            count(*) FILTER (WHERE status = 'failed') AS terminal_failures
        FROM pg_loco_queue WHERE status IN ('queued', 'processing', 'failed') GROUP BY name
    ",
        ))
        .await?;
    let mut counts: Map<String, Value> = QUEUES
        .into_iter()
        .map(|name| {
            (
                name.to_owned(),
                json!({
                    "queued": 0, "running": 0, "scheduled_retries": 0, "terminal_failures": 0,
                }),
            )
        })
        .collect();
    for row in rows {
        let name: String = row.try_get("", "name")?;
        if let Some(bucket) = counts.get_mut(&name) {
            for field in [
                "queued",
                "running",
                "scheduled_retries",
                "terminal_failures",
            ] {
                bucket[field] = json!(row.try_get::<i64>("", field)?);
            }
        }
    }
    println!("{}", Value::Object(counts));
    Ok(())
}

// Called only after the business transaction commits. Loco's enqueue owns its
// connection and transaction, so the business command cannot roll it back.
pub async fn notify(ctx: &AppContext, job: Option<Delivery>) {
    if let Some(job) = job
        && NotificationWorker::perform_later(ctx, job).await.is_err()
    {
        tracing::error!("Could not enqueue notification batch");
    }
}

pub async fn delete_files(ctx: &AppContext, keys: Vec<String>) {
    if !keys.is_empty()
        && FileDeletionWorker::perform_all_later(
            ctx,
            keys.into_iter().map(|key| DeleteFile { key }).collect(),
        )
        .await
        .is_err()
    {
        tracing::error!("Could not enqueue stored file deletion");
    }
}

pub async fn request_report(ctx: &AppContext, job: ReportJob) {
    if ReportWorker::perform_later(ctx, job).await.is_err() {
        tracing::error!("Could not enqueue report");
    }
}

pub async fn bound_transaction(tx: &DatabaseTransaction, deadline: Instant) -> Result<()> {
    let remaining = deadline
        .saturating_duration_since(Instant::now())
        .as_millis();
    if remaining == 0 {
        return Err(Problem::internal("job deadline elapsed"));
    }
    // A client-side timeout alone leaves a blocked server-side statement running.
    tx.query_one_raw(Statement::from_sql_and_values(
        tx.get_database_backend(),
        "SELECT set_config('transaction_timeout', $1, true)",
        [format!("{remaining}ms").into()],
    ))
    .await?;
    Ok(())
}

async fn start(db: &DatabaseConnection, key: &str) -> Result<i32> {
    let row = db
        .query_one_raw(Statement::from_sql_and_values(
            db.get_database_backend(),
            "INSERT INTO public.loco_job_attempts (job_key, starts) VALUES ($1, 1)
         ON CONFLICT (job_key) DO UPDATE SET starts = loco_job_attempts.starts + 1
         WHERE loco_job_attempts.starts < $2 RETURNING starts",
            [key.into(), MAX_ATTEMPTS.into()],
        ))
        .await?
        .ok_or_else(|| Problem::internal("job attempt budget exhausted"))?;
    Ok(row.try_get("", "starts")?)
}

async fn current(tx: &DatabaseTransaction, key: &str, attempt: i32) -> Result<bool> {
    let row = tx
        .query_one_raw(Statement::from_sql_and_values(
            tx.get_database_backend(),
            "SELECT starts FROM public.loco_job_attempts WHERE job_key = $1 FOR UPDATE",
            [key.into()],
        ))
        .await?
        .ok_or_else(|| Problem::internal("resolve job attempt"))?;
    Ok(row.try_get::<i32>("", "starts")? == attempt)
}

struct NotificationWorker(AppContext);

#[async_trait::async_trait]
impl BackgroundWorker<Delivery> for NotificationWorker {
    fn build(ctx: &AppContext) -> Self {
        Self(ctx.clone())
    }
    fn class_name() -> String {
        QUEUES[0].into()
    }
    fn max_retries() -> u32 {
        2
    }
    fn retry_backoff() -> Duration {
        RETRY_BACKOFF
    }

    async fn perform(&self, job: Delivery) -> loco_rs::Result<()> {
        let key = format!("notification/{}", job.command_id);
        let deadline = Instant::now() + ATTEMPT_LIMIT;
        let result = timeout_at(deadline, async {
            let attempt = start(&self.0.db, &key).await?;
            let tx = self.0.db.begin().await?;
            bound_transaction(&tx, deadline).await?;
            if current(&tx, &key, attempt).await? {
                job.write(&tx).await?;
            }
            tx.commit().await?;
            Ok::<(), Problem>(())
        })
        .await;
        result
            .ok()
            .and_then(std::result::Result::ok)
            .ok_or_else(|| Error::string("Notification delivery failed"))
    }
}

#[derive(Serialize, Deserialize)]
struct DeleteFile {
    key: String,
}

struct FileDeletionWorker(AppContext);

#[async_trait::async_trait]
impl BackgroundWorker<DeleteFile> for FileDeletionWorker {
    fn build(ctx: &AppContext) -> Self {
        Self(ctx.clone())
    }
    fn class_name() -> String {
        QUEUES[1].into()
    }
    fn max_retries() -> u32 {
        2
    }
    fn retry_backoff() -> Duration {
        RETRY_BACKOFF
    }

    async fn perform(&self, job: DeleteFile) -> loco_rs::Result<()> {
        let key = format!("deletion/{}", job.key);
        let result = tokio::time::timeout(ATTEMPT_LIMIT, async {
            start(&self.0.db, &key).await?;
            objects::delete(&self.0, &job.key).await
        })
        .await;
        result
            .ok()
            .and_then(std::result::Result::ok)
            .ok_or_else(|| Error::string("Stored file deletion failed"))
    }
}

struct ReportWorker(AppContext);

#[async_trait::async_trait]
impl BackgroundWorker<ReportJob> for ReportWorker {
    fn build(ctx: &AppContext) -> Self {
        Self(ctx.clone())
    }
    fn class_name() -> String {
        QUEUES[2].into()
    }
    fn max_retries() -> u32 {
        2
    }
    fn retry_backoff() -> Duration {
        RETRY_BACKOFF
    }

    async fn perform(&self, job: ReportJob) -> loco_rs::Result<()> {
        reports::perform(&self.0, job)
            .await
            .map_err(|_| Error::string("Report generation failed"))
    }
}
