mod auth;
mod clock;
mod db;
mod directory;
mod jobs;
mod notifications;
mod objects;
mod problem;
mod registration;
mod reports;
mod wire;
mod work;

use std::{
    collections::BTreeSet,
    env, fs, io,
    net::{IpAddr, SocketAddr},
    process::ExitCode,
    time::Duration,
};

use axum::{
    Router,
    extract::State,
    http::{Request, StatusCode},
    middleware,
    routing::{get, patch, post},
    serve::ListenerExt,
};
use sqlx::{
    ConnectOptions, PgPool,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use tokio::{
    net::TcpListener,
    signal::unix::{SignalKind, signal},
    time::timeout,
};
use tower_http::request_id::{MakeRequestId, RequestId, SetRequestIdLayer};

use directory::{memberships, organisations, roles};
use problem::{Kind, Result};

#[derive(Clone)]
struct AppState {
    db: PgPool,
    objects: object_store::aws::AmazonS3,
    passwords: auth::Passwords,
    business_now: chrono::DateTime<chrono::Utc>,
}

#[derive(Clone)]
struct IngressRequestId;

impl MakeRequestId for IngressRequestId {
    fn make_request_id<B>(&mut self, _: &Request<B>) -> Option<RequestId> {
        // Nginx supplies the ID before forwarding the request.
        None
    }
}

fn router(state: AppState) -> Router {
    Router::new()
        .route("/_bench/live", get(|| async { StatusCode::NO_CONTENT }))
        .route("/_bench/ready", get(ready))
        .route("/register", post(registration::register))
        .route(
            "/session",
            post(auth::create_session).delete(auth::delete_session),
        )
        .route("/me", get(auth::me))
        .route("/me/memberships", get(memberships::list_mine))
        .route(
            "/organisations/{organisationId}",
            get(organisations::get).patch(organisations::update),
        )
        .route(
            "/organisations/{organisationId}/memberships",
            get(memberships::list).post(memberships::create),
        )
        .route(
            "/organisations/{organisationId}/memberships/{membershipId}",
            patch(memberships::update),
        )
        .route(
            "/organisations/{organisationId}/roles",
            get(roles::list).post(roles::create),
        )
        .route(
            "/organisations/{organisationId}/roles/{roleId}",
            patch(roles::update).delete(roles::delete),
        )
        .merge(work::routes())
        .merge(notifications::routes())
        .merge(reports::routes())
        .fallback(|| async { problem::Problem::from(Kind::NotFound) })
        .layer(middleware::from_fn(problem::request_context))
        .layer(SetRequestIdLayer::x_request_id(IngressRequestId))
        .with_state(state)
}

async fn ready(State(state): State<AppState>) -> Result<StatusCode> {
    let dependencies = async {
        let (database, storage) = tokio::join!(
            sqlx::query("SELECT 1").execute(&state.db),
            objects::ready(&state.objects),
        );
        database.is_ok() && storage
    };
    match timeout(Duration::from_millis(750), dependencies).await {
        Ok(true) => Ok(StatusCode::NO_CONTENT),
        _ => Err(Kind::ServiceUnavailable.into()),
    }
}

fn physical_cores() -> Option<usize> {
    let status = fs::read_to_string("/proc/self/status").ok()?;
    let cpus = status
        .lines()
        .find_map(|line| line.strip_prefix("Cpus_allowed_list:"))?;
    let mut cores = BTreeSet::new();
    for range in cpus.trim().split(',') {
        let (start, end) = range.split_once('-').unwrap_or((range, range));
        for cpu in start.parse::<u32>().ok()?..=end.parse::<u32>().ok()? {
            let siblings = fs::read_to_string(format!(
                "/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list"
            ))
            .ok()?;
            cores.insert(siblings);
        }
    }
    (!cores.is_empty()).then_some(cores.len())
}

fn listen_addr() -> Option<SocketAddr> {
    let host = env::var("WB_LISTEN_HOST").ok()?.parse::<IpAddr>().ok()?;
    let port = env::var("WB_LISTEN_PORT").ok()?.parse::<u16>().ok()?;
    (host.is_loopback() && port != 0).then(|| SocketAddr::new(host, port))
}

async fn serve(cores: usize) -> std::result::Result<(), &'static str> {
    let business_now = clock::business_now()?;
    let address =
        listen_addr().ok_or("A loopback WB_LISTEN_HOST and WB_LISTEN_PORT are required")?;
    let max_connections = env::var("AXUM_DB_MAX_CONNECTIONS")
        .ok()
        .and_then(|value| value.parse::<u32>().ok())
        .filter(|max| *max > 0)
        .ok_or("A positive AXUM_DB_MAX_CONNECTIONS is required")?;
    let db = connect_database(max_connections, "public").await?;
    let state = AppState {
        db,
        objects: objects::connect()?,
        passwords: auth::Passwords::new(cores),
        business_now,
    };
    let listener = TcpListener::bind(address)
        .await
        .map_err(|_| "Listen failed")?
        .tap_io(|stream| {
            if stream.set_nodelay(true).is_err() {
                tracing::warn!("Could not set TCP_NODELAY");
            }
        });
    let mut term = signal(SignalKind::terminate()).map_err(|_| "SIGTERM handler setup failed")?;
    let mut interrupt =
        signal(SignalKind::interrupt()).map_err(|_| "SIGINT handler setup failed")?;
    tracing::info!(%address, bcrypt_slots = cores, max_connections, "Listening");
    axum::serve(listener, router(state))
        .with_graceful_shutdown(async move {
            tokio::select! {
                _ = term.recv() => {},
                _ = interrupt.recv() => {},
            }
            tracing::info!("Shutting down");
        })
        .await
        .map_err(|_| "HTTP server failed")
}

async fn connect_database(
    max_connections: u32,
    search_path: &str,
) -> std::result::Result<PgPool, &'static str> {
    let options = env::var("WB_DATABASE_URL")
        .map_err(|_| "WB_DATABASE_URL is required")?
        .parse::<PgConnectOptions>()
        .map_err(|_| "WB_DATABASE_URL is invalid")?
        .application_name("wb-axum")
        .options([("timezone", "UTC"), ("search_path", search_path)])
        .disable_statement_logging();
    PgPoolOptions::new()
        .max_connections(max_connections)
        .min_connections(0)
        .acquire_timeout(Duration::from_secs(2))
        .test_before_acquire(true)
        .connect_with(options)
        .await
        .map_err(|_| "PostgreSQL connection failed")
}

async fn run_command(command: &str) -> std::result::Result<(), &'static str> {
    match command {
        "serve" => {
            let cores = physical_cores()
                .ok_or("Could not read the effective Linux physical core allocation")?;
            serve(cores).await
        }
        "work" => jobs::run(connect_database(5, "public").await?, objects::connect()?).await,
        "bookkeeping" => jobs::bookkeeping(connect_database(2, "public,apalis").await?)
            .await
            .map_err(|_| "Bookkeeping failed"),
        "queue-inspect" => jobs::inspect(connect_database(1, "public").await?)
            .await
            .map_err(|_| "Queue inspection failed"),
        _ => Err("Expected serve, work, bookkeeping or queue-inspect"),
    }
}

fn run() -> std::result::Result<(), &'static str> {
    let command = env::args().nth(1).ok_or("A process command is required")?;
    let threads = if command == "serve" {
        env::var("AXUM_TOKIO_THREADS")
            .ok()
            .and_then(|value| value.parse::<usize>().ok())
            .filter(|threads| *threads > 0)
            .ok_or("A positive AXUM_TOKIO_THREADS is required")?
    } else {
        2
    };
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(threads)
        .enable_all()
        .build()
        .map_err(|_| "Tokio startup failed")?
        .block_on(run_command(&command))
}

fn main() -> ExitCode {
    tracing_subscriber::fmt()
        .json()
        .with_max_level(tracing::Level::INFO)
        .with_writer(io::stderr)
        .init();
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            tracing::error!(message, "Axum entry failed");
            ExitCode::FAILURE
        }
    }
}
