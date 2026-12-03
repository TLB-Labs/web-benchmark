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
    config::{AwsStorageConfig, Config, StorageConfig},
    controller::{AppRoutes, Routes},
    environment::Environment,
};
use tokio::net::TcpListener;

use crate::{auth::Passwords, clock, controllers, migration::Migrator, problem};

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
    config.database.uri = required("WB_DATABASE_URL")?;
    Ok(())
}

pub async fn bookkeeping(environment: &Environment) -> Result<()> {
    let mut config = App::load_config(environment).await?;
    configure_database(&mut config)?;
    let database = loco_rs::db::connect(&config.database).await?;
    loco_rs::db::migrate::<Migrator>(&database).await?;
    Ok(())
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
        config.storage = StorageConfig::Aws(AwsStorageConfig {
            bucket: required("WB_S3_BUCKET")?,
            region: required("WB_S3_REGION")?,
            endpoint: Some(required("WB_S3_ENDPOINT")?),
            access_key_id: Some(required("WB_S3_ACCESS_KEY_ID")?),
            secret_access_key: Some(required("WB_S3_SECRET_ACCESS_KEY")?),
            session_token: None,
        });
        let listen = address()?;
        config.server.binding = listen.ip().to_string();
        config.server.port = i32::from(listen.port());
        boot::create_app::<Self, Migrator>(mode, environment, config).await
    }

    async fn after_context(ctx: AppContext) -> Result<AppContext> {
        ctx.shared_store.insert(Passwords::for_host()?);
        ctx.shared_store.insert(clock::business_now()?);
        Ok(ctx)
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

    async fn connect_workers(_: &AppContext, _: &loco_rs::bgworker::Queue) -> Result<()> {
        Ok(())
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
    match tokio::time::timeout(Duration::from_millis(750), ctx.db.ping()).await {
        Ok(Ok(())) => Ok(StatusCode::NO_CONTENT),
        _ => Err(problem::Kind::ServiceUnavailable.into()),
    }
}
