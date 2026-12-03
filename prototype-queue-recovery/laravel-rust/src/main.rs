use std::{env, process::ExitCode, time::Duration};

use laravel::{
    Application, Result,
    config::database::ConnectionConfig,
    console::{Console, command},
    container::Inject,
    queue::{Queueable, job},
};
use sqlx::{PgPool, postgres::PgPoolOptions};

struct Events(PgPool);

#[derive(Queueable)]
struct Probe {
    key: String,
    seconds: u64,
    fail: bool,
}

#[job(tries = 3, backoff = 2.seconds(), timeout = 125.seconds())]
impl Probe {
    async fn handle(self, events: Inject<Events>) -> Result<()> {
        let host = env::var("HOSTNAME").unwrap();
        let attempt: i64 = sqlx::query_scalar("select probe_start($1,$2)")
            .bind(&self.key)
            .bind(&host)
            .fetch_one(&events.0)
            .await
            .map_err(std::io::Error::other)?;
        if attempt == 1 {
            tokio::time::sleep(Duration::from_secs(self.seconds)).await;
        }
        sqlx::query("select probe_event($1,$2,$3)")
            .bind(&self.key)
            .bind(&host)
            .bind(if self.fail { "error" } else { "finish" })
            .execute(&events.0)
            .await
            .map_err(std::io::Error::other)?;
        if self.fail {
            return Err(std::io::Error::other("synthetic failure").into());
        }
        Ok(())
    }
}

#[command("enqueue")]
pub async fn enqueue(key: String, seconds: u64, fail: u8) -> Result<()> {
    Probe { key, seconds, fail: fail == 1 }.dispatch().await?;
    Ok(())
}

#[command("status")]
pub async fn status(key: String, events: Inject<Events>, console: &mut Console) -> Result<()> {
    let failed: bool = sqlx::query_scalar("select exists (select from failed_jobs where payload like $1)")
        .bind(format!("%{key}%"))
        .fetch_one(&events.0)
        .await
        .map_err(std::io::Error::other)?;
    console.line(if failed { "failed" } else { "no failed record" });
    Ok(())
}

fn main() -> ExitCode {
    Application::configure()
        .with_config(|config, _| {
            config.database.connections.insert(
                "pgsql".into(), ConnectionConfig::new(env::var("DATABASE_URL").unwrap()),
            );
            config.database.default = "pgsql".into();
            config.queue.default = "database".into();
        })
        .with_services(|services| {
            services.singleton(|_| async { Ok(Events(PgPoolOptions::new()
                .max_connections(2)
                .connect_lazy(&env::var("DATABASE_URL").unwrap())
                .unwrap())) });
        })
        .with_migrations(laravel::db::migrations!("migrations"))
        .run()
}
