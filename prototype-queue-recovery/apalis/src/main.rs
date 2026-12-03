use std::{env, pin::Pin, time::Duration};

use apalis::{layers::retry::backoff::Backoff, prelude::*};
use apalis_postgres::{Config, PostgresStorage};
use serde::{Deserialize, Serialize};
use sqlx::{PgPool, postgres::PgPoolOptions};
use tokio::{signal::unix::{SignalKind, signal}, time::Sleep};

#[derive(Clone, Debug, Deserialize, Serialize)]
struct Job {
    key: String,
    seconds: u64,
    fail: bool,
}

#[derive(Clone)]
struct TwoSeconds;

impl Backoff for TwoSeconds {
    type Future = Pin<Box<Sleep>>;

    fn next_backoff(&mut self) -> Self::Future {
        Box::pin(tokio::time::sleep(Duration::from_secs(2)))
    }
}

async fn perform(job: Job, pool: Data<PgPool>) -> Result<(), BoxDynError> {
    let host = env::var("HOSTNAME")?;
    let durable_attempts = env::var("DURABLE_ATTEMPTS").as_deref() == Ok("1");
    let statement = if durable_attempts {
        "select probe_claim($1,$2,3)"
    } else {
        "select probe_start($1,$2)"
    };
    let attempt: i64 = sqlx::query_scalar(statement)
        .bind(&job.key)
        .bind(&host)
        .fetch_one(&*pool)
        .await?;
    if attempt == 0 {
        return Err(AbortError::new(std::io::Error::other("attempt budget exhausted")).into());
    }
    if attempt == 1 || job.key == "crash-budget" {
        tokio::time::sleep(Duration::from_secs(job.seconds)).await;
    }
    sqlx::query("select probe_event($1,$2,$3)")
        .bind(&job.key)
        .bind(&host)
        .bind(if job.fail { "error" } else { "finish" })
        .execute(&*pool)
        .await?;
    if job.fail {
        if durable_attempts && attempt == 3 {
            return Err(AbortError::new(std::io::Error::other("third attempt failed")).into());
        }
        return Err(std::io::Error::other("synthetic failure").into());
    }
    Ok(())
}

#[tokio::main(worker_threads = 2)]
async fn main() -> Result<(), BoxDynError> {
    let pool = PgPoolOptions::new().max_connections(5).connect(&env::var("DATABASE_URL")?).await?;
    let config = Config::default()
        .queue("probe")
        .batch_size(1)
        .heartbeat_interval(Duration::from_secs(1))
        .missed_heartbeats(10);
    let mut storage = PostgresStorage::new(&pool).with_config(config);
    let args: Vec<_> = env::args().skip(1).collect();
    match args[0].as_str() {
        "setup" => PostgresStorage::setup(&pool).await?,
        "enqueue" => {
            storage.push_task(TaskBuilder::new(Job {
                key: args[1].clone(), seconds: args[2].parse()?, fail: args[3] == "1",
            }).max_attempts(3).build()).await?;
        }
        "status" => {
            let state: String = sqlx::query_scalar(
                "select status from apalis.jobs where convert_from(job, 'UTF8')::jsonb->>'key' = $1",
            ).bind(&args[1]).fetch_one(&pool).await?;
            println!("{state}");
        }
        "work" => {
            let mut term = signal(SignalKind::terminate())?;
            WorkerBuilder::new(env::var("HOSTNAME")?)
                .backend(storage.with_pubsub())
                .concurrency(1)
                .retry(RetryPolicy::retries(2).with_backoff(TwoSeconds))
                .timeout(Duration::from_secs(125))
                .data(pool)
                .build(perform)
                .run_until(async move {
                    term.recv().await;
                    Ok::<_, std::io::Error>(())
                })
                .await?;
        }
        _ => panic!("expected setup, enqueue, status or work"),
    }
    Ok(())
}
