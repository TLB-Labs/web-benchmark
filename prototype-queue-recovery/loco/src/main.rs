use std::{env, time::Duration};

use async_trait::async_trait;
use loco_rs::{
    app::AppContext,
    bgworker::{BackgroundWorker, pg},
    config::{PostgresQueueConfig, ReaperConfig},
};
use serde::{Deserialize, Serialize};
use sqlx::{PgPool, postgres::PgPoolOptions};
use tokio::signal::unix::{SignalKind, signal};

#[derive(Serialize, Deserialize)]
struct Job {
    key: String,
    seconds: u64,
    fail: bool,
}

struct Probe(PgPool);

#[async_trait]
impl BackgroundWorker<Job> for Probe {
    fn build(_: &AppContext) -> Self {
        Self(
            PgPoolOptions::new()
                .max_connections(2)
                .connect_lazy(&env::var("DATABASE_URL").unwrap())
                .unwrap(),
        )
    }

    fn max_retries() -> u32 {
        2
    }

    fn retry_backoff() -> Duration {
        Duration::from_secs(2)
    }

    async fn perform(&self, job: Job) -> loco_rs::Result<()> {
        let host = env::var("HOSTNAME").unwrap();
        let attempt: i64 = sqlx::query_scalar("select probe_start($1,$2)")
            .bind(&job.key)
            .bind(&host)
            .fetch_one(&self.0)
            .await?;
        if attempt == 1 {
            tokio::time::sleep(Duration::from_secs(job.seconds)).await;
        }
        let event = if job.fail { "error" } else { "finish" };
        sqlx::query("select probe_event($1,$2,$3)")
            .bind(&job.key)
            .bind(&host)
            .bind(event)
            .execute(&self.0)
            .await?;
        if job.fail {
            return Err(loco_rs::Error::string("synthetic failure"));
        }
        Ok(())
    }
}

#[tokio::main(worker_threads = 2)]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let uri = env::var("DATABASE_URL")?;
    let pool = PgPoolOptions::new().max_connections(2).connect_lazy(&uri)?;
    let queue = pg::create_provider(&PostgresQueueConfig {
        uri,
        dangerously_flush: false,
        enable_logging: false,
        max_connections: 4,
        min_connections: 1,
        connect_timeout: 5000,
        idle_timeout: 60000,
        poll_interval_sec: 1,
        num_workers: 1,
        reaper: Some(ReaperConfig {
            age_minutes: env::var("REAPER_AGE")?.parse()?,
            interval_seconds: env::var("REAPER_INTERVAL")?.parse()?,
        }),
        retention: None,
    }).await?;
    let args: Vec<_> = env::args().skip(1).collect();
    match args[0].as_str() {
        "setup" => queue.setup().await?,
        "enqueue" => {
            queue.enqueue(Probe::class_name(), None, Job {
                key: args[1].clone(), seconds: args[2].parse()?, fail: args[3] == "1",
            }, None, None).await?;
        }
        "status" => {
            let state: String = sqlx::query_scalar(
                "select status from pg_loco_queue where task_data->>'key' = $1",
            ).bind(&args[1]).fetch_one(&pool).await?;
            println!("{state}");
        }
        "work" => {
            queue.register(Probe(pool)).await?;
            let mut term = signal(SignalKind::terminate())?;
            let run = queue.run(Vec::new());
            tokio::pin!(run);
            tokio::select! {
                result = &mut run => result?,
                _ = term.recv() => {
                    queue.shutdown()?;
                    run.await?;
                }
            }
        }
        _ => panic!("expected setup, enqueue, status or work"),
    }
    Ok(())
}
