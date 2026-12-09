use std::{
    env,
    net::{IpAddr, SocketAddr},
    path::Path,
    time::Duration,
};

use axum::{
    Router, extract::State, http::StatusCode, middleware, routing::get, serve::ListenerExt,
};
use loco_rs::{
    Error, Result,
    app::{AppContext, Hooks},
    boot::{self, BootResult, ServeParams, StartMode},
    config::{Config, QueueConfig},
    controller::{AppRoutes, Routes},
    environment::Environment,
    storage::{Storage, drivers::opendal_adapter::OpendalAdapter},
};
use opendal::{Operator, layers::RetryLayer, services::S3};
use tokio::net::TcpListener;

use crate::{auth::Passwords, clock, controllers, jobs, migration::Migrator, problem};

pub struct App;

fn required(name: &'static str) -> Result<String> {
    env::var(name)
        .ok()
        .filter(|value| !value.is_empty())
        .ok_or_else(|| Error::Message(format!("{name} is required")))
}

fn address() -> Result<SocketAddr> {
    let host = required("WB_LISTEN_HOST")?
        .parse::<IpAddr>()
        .ok()
        .filter(IpAddr::is_loopback);
    let port = required("WB_LISTEN_PORT")?
        .parse::<u16>()
        .ok()
        .filter(|port| *port > 0);
    match (host, port) {
        (Some(host), Some(port)) => Ok(SocketAddr::new(host, port)),
        _ => Err(Error::Message(
            "A loopback WB_LISTEN_HOST and WB_LISTEN_PORT are required".into(),
        )),
    }
}

fn configure_database(config: &mut Config) -> Result<()> {
    let uri = required("WB_DATABASE_URL")?;
    config.database.uri = uri.clone();
    let Some(QueueConfig::Postgres(queue)) = config.queue.as_mut() else {
        return Err(Error::string("PostgreSQL queue configuration required"));
    };
    queue.uri = uri;
    Ok(())
}

pub async fn bookkeeping(environment: &Environment) -> Result<()> {
    let mut config = App::load_config(environment).await?;
    configure_database(&mut config)?;
    let database = loco_rs::db::connect(&config.database).await?;
    loco_rs::db::migrate::<Migrator>(&database).await?;
    let queue = loco_rs::bgworker::create_queue_provider(&config)
        .await?
        .ok_or_else(|| Error::string("PostgreSQL queue required"))?;
    queue.setup().await?;
    Ok(())
}

pub async fn queue_inspect(environment: &Environment) -> Result<()> {
    let mut config = App::load_config(environment).await?;
    configure_database(&mut config)?;
    config.database.max_connections = 1;
    let database = loco_rs::db::connect(&config.database).await?;
    jobs::inspect(&database)
        .await
        .map_err(|_| Error::string("Queue inspection failed"))
}

#[async_trait::async_trait]
impl Hooks for App {
    fn app_name() -> &'static str {
        "wb_loco"
    }

    async fn boot(
        mode: StartMode,
        environment: &Environment,
        mut config: Config,
    ) -> Result<BootResult> {
        configure_database(&mut config)?;
        config.database.max_connections = required("LOCO_DB_MAX_CONNECTIONS")?
            .parse()
            .ok()
            .filter(|limit| *limit >= config.database.min_connections && *limit > 0)
            .ok_or_else(|| {
                Error::Message("LOCO_DB_MAX_CONNECTIONS must be a positive pool size".into())
            })?;
        if let Some(QueueConfig::Postgres(queue)) = config.queue.as_mut() {
            if matches!(mode, StartMode::ServerOnly) {
                // The web process enqueues and pings. Worker connections
                // also cover reservations, heartbeats and reaping.
                queue.max_connections = 2;
            } else if let Ok(workers) = env::var("LOCO_QUEUE_WORKERS") {
                queue.num_workers = workers
                    .parse()
                    .ok()
                    .filter(|count| *count > 0)
                    .ok_or_else(|| Error::string("LOCO_QUEUE_WORKERS must be positive"))?;
            }
        }
        if matches!(mode, StartMode::ServerOnly) {
            let listen = address()?;
            config.server.binding = listen.ip().to_string();
            config.server.port = i32::from(listen.port());
        }
        // create_app also converges queue DDL. The platform runs that step
        // through bookkeeping before switching to the runtime database role.
        let ctx = boot::create_context::<Self>(environment, config).await?;
        boot::run_app::<Self>(&mode, ctx).await
    }

    async fn after_context(ctx: AppContext) -> Result<AppContext> {
        ctx.shared_store.insert(Passwords::for_host()?);
        ctx.shared_store.insert(clock::business_now()?);
        if required("WB_S3_FORCE_PATH_STYLE")? != "true" {
            return Err(Error::string("Loco S3 requires path-style addressing"));
        }
        let s3 = S3::default()
            .bucket(&required("WB_S3_BUCKET")?)
            .region(&required("WB_S3_REGION")?)
            .endpoint(&required("WB_S3_ENDPOINT")?)
            .access_key_id(&required("WB_S3_ACCESS_KEY_ID")?)
            .secret_access_key(&required("WB_S3_SECRET_ACCESS_KEY")?);
        let operator = Operator::new(s3).map_err(|_| Error::string("S3 configuration failed"))?;
        let storage = Storage::single(Box::new(OpendalAdapter::new(operator.clone())));
        ctx.shared_store
            .insert(operator.layer(RetryLayer::default().with_jitter()));
        Ok(ctx.into_builder().storage(storage.into()).build())
    }

    fn routes(_: &AppContext) -> AppRoutes {
        AppRoutes::empty().add_routes(vec![
            Routes::new()
                .add("/_bench/live", get(|| async { StatusCode::NO_CONTENT }))
                .add("/_bench/ready", get(ready)),
            controllers::identity::routes(),
            controllers::organisations::routes(),
            controllers::memberships::routes(),
            controllers::roles::routes(),
            controllers::customers::routes(),
            controllers::projects::routes(),
            controllers::tasks::routes(),
            controllers::work_orders::routes(),
            controllers::contributions::comments::routes(),
            controllers::contributions::attachments::routes(),
            controllers::activity_log::routes(),
            controllers::dashboard::routes(),
            controllers::notifications::routes(),
            controllers::reports::routes(),
        ])
    }

    async fn before_routes(_: &AppContext) -> Result<Router<AppContext>> {
        Ok(Router::new().fallback(|| async { problem::Problem::from(problem::Kind::NotFound) }))
    }

    async fn after_routes(router: Router, _: &AppContext) -> Result<Router> {
        Ok(router.layer(middleware::from_fn(problem::request_context)))
    }

    async fn serve(router: Router, ctx: &AppContext, params: &ServeParams) -> Result<()> {
        let listener = TcpListener::bind((params.binding.as_str(), params.port as u16))
            .await?
            .tap_io(|stream| {
                if stream.set_nodelay(true).is_err() {
                    tracing::warn!("Could not set TCP_NODELAY");
                }
            });
        tracing::info!("Listening");
        let ctx = ctx.clone();
        axum::serve(listener, router)
            .with_graceful_shutdown(async move {
                boot::shutdown_signal().await;
                tracing::info!("Shutting down");
                Self::on_shutdown(&ctx).await;
            })
            .await?;
        Ok(())
    }

    async fn connect_workers(ctx: &AppContext, queue: &loco_rs::bgworker::Queue) -> Result<()> {
        jobs::register(ctx, queue).await
    }

    fn register_tasks(_: &mut loco_rs::task::Tasks) {}

    async fn truncate(_: &AppContext) -> Result<()> {
        Err(Error::Message(
            "The platform owns canonical database preparation".into(),
        ))
    }

    async fn seed(_: &AppContext, _: &Path) -> Result<()> {
        Err(Error::Message(
            "The platform owns dataset preparation".into(),
        ))
    }
}

async fn ready(State(ctx): State<AppContext>) -> problem::Result<StatusCode> {
    let checks = async {
        ctx.db.ping().await.map_err(|_| ())?;
        let queue = ctx.queue_provider.as_ref().ok_or(())?;
        queue.ping().await.map_err(|_| ())?;
        ctx.storage
            .list(Path::new("_health"), false)
            .await
            .map(|_| ())
            .map_err(|_| ())
    };
    match tokio::time::timeout(Duration::from_millis(750), checks).await {
        Ok(Ok(())) => Ok(StatusCode::NO_CONTENT),
        _ => Err(problem::Kind::ServiceUnavailable.into()),
    }
}
