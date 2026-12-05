use std::{env, io, path::PathBuf, sync::Arc, time::Duration};

use apalis::prelude::*;
use apalis_postgres::{Config, PostgresStorage};
use object_store::aws::AmazonS3;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::{PgConnection, PgPool, Postgres, Transaction};
use tokio::{
    sync::Notify,
    time::{Instant, timeout_at},
};

use crate::{
    notifications::Delivery,
    objects,
    problem::{Problem, Result},
    reports,
};

const QUEUE: &str = "business-jobs";
const JOB_KINDS: [&str; 3] = ["notifications", "file-deletions", "reports"];
pub const MAX_ATTEMPTS: i32 = 3;
const LIMIT: Duration = Duration::from_secs(120);

#[derive(Deserialize, Serialize)]
pub enum Job {
    Notifications(Delivery),
    DeleteFile(String),
    Report { organisation: i64, id: i64 },
}

impl Job {
    fn kind(&self) -> &'static str {
        match self {
            Self::Notifications(_) => JOB_KINDS[0],
            Self::DeleteFile(_) => JOB_KINDS[1],
            Self::Report { .. } => JOB_KINDS[2],
        }
    }
}

pub async fn enqueue(conn: &mut PgConnection, job: Job) -> Result<()> {
    // PostgresStorage's public sink owns its transaction. Insert the same JSON
    // envelope on the command connection so PostgreSQL commits both together.
    let payload = serde_json::to_vec(&job).map_err(|_| Problem::internal("encode queue job"))?;
    sqlx::query(
        "INSERT INTO apalis.jobs (id, job_type, job, max_attempts, metadata)
        VALUES (apalis.generate_ulid(), $1, $2, $3, apalis.hstore('kind', $4::text))",
    )
    .bind(QUEUE)
    .bind(payload)
    .bind(MAX_ATTEMPTS)
    .bind(job.kind())
    .execute(conn)
    .await?;
    Ok(())
}

pub async fn bookkeeping(pool: PgPool) -> Result<()> {
    sqlx::raw_sql(include_str!("../migrations/0000_queue_schema.sql"))
        .execute(&pool)
        .await?;
    PostgresStorage::setup(&pool)
        .await
        .map_err(|_| Problem::internal("migrate Apalis queue"))?;
    sqlx::raw_sql(include_str!("../migrations/0001_job_attempts.sql"))
        .execute(&pool)
        .await?;
    Ok(())
}

pub async fn inspect(pool: PgPool) -> Result<()> {
    let rows: Vec<(String, Value)> = sqlx::query_as(
        "SELECT kind,
        jsonb_build_object(
            'queued', count(*) FILTER (WHERE status = 'Pending'),
            'running', count(*) FILTER (WHERE status IN ('Queued', 'Running')),
            'scheduled_retries', count(*) FILTER (WHERE status = 'Failed'),
            'terminal_failures', count(*) FILTER (WHERE status = 'Killed')
        ) FROM unnest($1::text[]) AS kind LEFT JOIN apalis.jobs
            ON job_type = $2 AND metadata OPERATOR(apalis.->) 'kind' = kind
        GROUP BY kind",
    )
    .bind(&JOB_KINDS[..])
    .bind(QUEUE)
    .fetch_all(&pool)
    .await?;
    println!("{}", Value::Object(rows.into_iter().collect()));
    Ok(())
}

pub async fn bound_transaction(conn: &mut PgConnection, deadline: Instant) -> Result<()> {
    let millis = deadline
        .saturating_duration_since(Instant::now())
        .as_millis();
    if millis == 0 {
        return Err(Problem::internal("job deadline elapsed"));
    }
    sqlx::query("SELECT set_config('transaction_timeout', $1, true)")
        .bind(format!("{millis}ms"))
        .execute(conn)
        .await?;
    Ok(())
}

struct Reservation {
    id: String,
    worker: String,
}

impl Reservation {
    async fn lock(&self, conn: &mut PgConnection) -> Result<bool> {
        Ok(sqlx::query_scalar::<_, String>(
            "SELECT id FROM apalis.jobs WHERE id = $1 AND lock_by = $2
                AND status IN ('Queued', 'Running') FOR UPDATE",
        )
        .bind(&self.id)
        .bind(&self.worker)
        .fetch_optional(conn)
        .await?
        .is_some())
    }

    async fn count_start(&self, conn: &mut PgConnection) -> Result<Option<i32>> {
        Ok(sqlx::query_scalar(
            "INSERT INTO apalis.job_starts (job_id, starts) VALUES ($1, 1)
            ON CONFLICT (job_id) DO UPDATE SET starts = apalis.job_starts.starts + 1
            WHERE apalis.job_starts.starts < $2 RETURNING starts",
        )
        .bind(&self.id)
        .bind(MAX_ATTEMPTS)
        .fetch_optional(conn)
        .await?)
    }

    async fn settle(
        &self,
        mut tx: Transaction<'_, Postgres>,
        attempt: i32,
        result: Settlement,
    ) -> Result<()> {
        let (status, last_result) = match result {
            Settlement::Done => ("Done", json!({"Ok": null})),
            Settlement::Retry => ("Failed", json!({"Err": "Job attempt failed"})),
            Settlement::Killed => ("Killed", json!({"Err": "Job attempt budget exhausted"})),
        };
        let updated = sqlx::query("UPDATE apalis.jobs SET status = $3, attempts = $4,
                last_result = $5, lock_at = NULL, lock_by = NULL,
                done_at = CASE WHEN $3 = 'Failed' THEN NULL ELSE clock_timestamp() END,
                run_at = CASE WHEN $3 = 'Failed' THEN clock_timestamp() + interval '2 seconds' ELSE run_at END
            WHERE id = $1 AND lock_by = $2 AND status IN ('Queued', 'Running')")
            .bind(&self.id).bind(&self.worker).bind(status).bind(attempt).bind(last_result)
            .execute(&mut *tx).await?;
        if updated.rows_affected() == 1 {
            tx.commit().await?;
        } else {
            tx.rollback().await?;
        }
        Ok(())
    }
}

enum Settlement {
    Done,
    Retry,
    Killed,
}

#[derive(Clone)]
struct Dependencies {
    pool: PgPool,
    store: AmazonS3,
    fatal: Arc<Notify>,
}

async fn execute(job: Job, reservation: &Reservation, deps: &Dependencies) -> Result<()> {
    let deadline = Instant::now() + LIMIT;
    let mut tx = deps.pool.begin().await?;
    bound_transaction(&mut tx, deadline).await?;
    if !reservation.lock(&mut tx).await? {
        return Ok(());
    }
    if let Job::Report { organisation, id } = job {
        let Some((report, exhausted)) = reports::start(&mut tx, organisation, id).await? else {
            return reservation.settle(tx, MAX_ATTEMPTS, Settlement::Done).await;
        };
        tx.commit().await?;
        let attempt = report.attempt_number();
        if !exhausted {
            let run = async {
                let outcome = reports::generate(&deps.pool, &deps.store, &report, deadline).await?;
                let mut tx = deps.pool.begin().await?;
                bound_transaction(&mut tx, deadline).await?;
                if !reservation.lock(&mut tx).await? {
                    return Ok(());
                }
                reports::publish(&mut tx, &report, outcome).await?;
                reservation.settle(tx, attempt, Settlement::Done).await
            };
            if matches!(timeout_at(deadline, run).await, Ok(Ok(()))) {
                return Ok(());
            }
        }
        let mut tx = deps.pool.begin().await?;
        bound_transaction(&mut tx, Instant::now() + Duration::from_secs(5)).await?;
        if !reservation.lock(&mut tx).await? {
            return Ok(());
        }
        let result = if attempt < MAX_ATTEMPTS {
            Settlement::Retry
        } else {
            reports::publish(&mut tx, &report, reports::Outcome::Exhausted).await?;
            Settlement::Killed
        };
        return reservation.settle(tx, attempt, result).await;
    }

    let Some(attempt) = reservation.count_start(&mut tx).await? else {
        return reservation
            .settle(tx, MAX_ATTEMPTS, Settlement::Killed)
            .await;
    };
    tx.commit().await?;

    let run = async {
        let mut tx = deps.pool.begin().await?;
        bound_transaction(&mut tx, deadline).await?;
        match job {
            Job::Notifications(delivery) => delivery.write(&mut tx).await?,
            Job::DeleteFile(key) => objects::delete(&deps.store, &key).await?,
            Job::Report { .. } => unreachable!("report attempts use the report row"),
        }
        reservation.settle(tx, attempt, Settlement::Done).await
    };
    if matches!(timeout_at(deadline, run).await, Ok(Ok(()))) {
        return Ok(());
    }
    let mut tx = deps.pool.begin().await?;
    bound_transaction(&mut tx, Instant::now() + Duration::from_secs(5)).await?;
    let result = if attempt < MAX_ATTEMPTS {
        Settlement::Retry
    } else {
        Settlement::Killed
    };
    reservation.settle(tx, attempt, result).await
}

async fn perform(
    job: Job,
    id: TaskId,
    worker: WorkerContext,
    deps: Data<Dependencies>,
) -> std::result::Result<(), BoxDynError> {
    let reservation = Reservation {
        id: id.to_string(),
        worker: worker.name().to_owned(),
    };
    if execute(job, &reservation, &deps).await.is_err() {
        // Stop the process so its abandoned reservation becomes recoverable by Apalis.
        deps.fatal.notify_one();
        return Err(io::Error::other("Could not settle job reservation").into());
    }
    Ok(())
}

async fn publish_ready(pool: &PgPool, name: &str, path: PathBuf) -> Result<()> {
    loop {
        let registered: bool =
            sqlx::query_scalar("SELECT EXISTS (SELECT 1 FROM apalis.workers WHERE id = $1)")
                .bind(name)
                .fetch_one(pool)
                .await?;
        if registered {
            break;
        }
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    let temporary = path.with_extension("tmp");
    tokio::fs::write(&temporary, b"ready\n")
        .await
        .map_err(|_| Problem::internal("write worker readiness"))?;
    tokio::fs::rename(temporary, &path)
        .await
        .map_err(|_| Problem::internal("publish worker readiness"))?;
    Ok(())
}

pub async fn run(pool: PgPool, store: AmazonS3) -> std::result::Result<(), &'static str> {
    let concurrency = env::var("APALIS_CONCURRENCY")
        .unwrap_or_else(|_| "1".into())
        .parse::<usize>()
        .ok()
        .filter(|count| *count > 0)
        .ok_or("APALIS_CONCURRENCY must be positive")?;
    let name: String = sqlx::query_scalar("SELECT gen_random_uuid()::text")
        .fetch_one(&pool)
        .await
        .map_err(|_| "Could not allocate an Apalis worker ID")?;
    let path = env::var_os("WB_WORKER_READY_FILE").ok_or("Worker ready file is required")?;
    let term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
        .map_err(|_| "Worker SIGTERM handler setup failed")?;
    let interrupt = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::interrupt())
        .map_err(|_| "Worker SIGINT handler setup failed")?;
    let fatal = Arc::new(Notify::new());
    let config = Config::default()
        .queue(QUEUE)
        .batch_size(1)
        .heartbeat_interval(Duration::from_secs(1))
        .missed_heartbeats(10)
        .persist_results(false);
    let storage = PostgresStorage::new(&pool)
        .with_config(config)
        .with_pubsub();
    let mut signals = Some((term, interrupt));
    let finished = Arc::new(Notify::new());
    let completed = Arc::clone(&finished);
    let worker = WorkerBuilder::new(name.clone())
        .backend(storage)
        .concurrency(concurrency)
        .data(Dependencies {
            pool: pool.clone(),
            store,
            fatal: Arc::clone(&fatal),
        })
        .on_event(move |_, event| match event {
            Event::Error(_) => {
                tracing::warn!("Apalis worker error");
                completed.notify_one();
            }
            Event::Success(_) => completed.notify_one(),
            _ => {}
        })
        .build(perform)
        .run_with_ctx(move |context| {
            let finished = Arc::clone(&finished);
            let (mut term, mut interrupt) = signals.take().expect("one worker shutdown future");
            async move {
                tokio::select! { _ = term.recv() => {}, _ = interrupt.recv() => {} }
                // Pausing prevents new reservations while Apalis keeps the
                // running job's lease alive through the platform's grace period.
                context.pause()?;
                while context.has_pending_tasks() {
                    finished.notified().await;
                }
                context.stop()
            }
        });
    let readiness = async {
        publish_ready(&pool, &name, PathBuf::from(path))
            .await
            .map_err(|_| "Worker readiness failed")?;
        std::future::pending::<std::result::Result<(), &'static str>>().await
    };
    tokio::select! {
        result = worker => result.map_err(|_| "Apalis worker failed"),
        _ = fatal.notified() => Err("Worker could not settle its queue reservation"),
        result = readiness => result,
    }
}
