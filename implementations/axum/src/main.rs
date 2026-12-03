mod auth;
mod clock;
mod db;
mod directory;
mod problem;
mod registration;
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
        .fallback(|| async { problem::Problem::from(Kind::NotFound) })
        .layer(middleware::from_fn(problem::request_context))
        .layer(SetRequestIdLayer::x_request_id(IngressRequestId))
        .with_state(state)
}

async fn ready(State(state): State<AppState>) -> Result<StatusCode> {
    match timeout(
        Duration::from_millis(750),
        sqlx::query("SELECT 1").execute(&state.db),
    )
    .await
    {
        Ok(Ok(_)) => Ok(StatusCode::NO_CONTENT),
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
    let options = env::var("WB_DATABASE_URL")
        .map_err(|_| "WB_DATABASE_URL is required")?
        .parse::<PgConnectOptions>()
        .map_err(|_| "WB_DATABASE_URL is invalid")?
        .application_name("wb-axum")
        .options([("timezone", "UTC")])
        .disable_statement_logging();
    let max_connections = env::var("AXUM_DB_MAX_CONNECTIONS")
        .ok()
        .and_then(|value| value.parse::<u32>().ok())
        .filter(|max| *max > 0)
        .ok_or("A positive AXUM_DB_MAX_CONNECTIONS is required")?;
    let db = PgPoolOptions::new()
        .max_connections(max_connections)
        .min_connections(0)
        .acquire_timeout(Duration::from_secs(2))
        .test_before_acquire(true)
        .connect_with(options)
        .await
        .map_err(|_| "PostgreSQL connection failed")?;
    let state = AppState {
        db,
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

fn run() -> std::result::Result<(), &'static str> {
    match env::args().nth(1).as_deref() {
        // Shell-free runtime image with one binary and no shell. The platform
        // already owns canonical migrations and there are no internal objects.
        Some("bookkeeping") => return Ok(()),
        Some("serve") => {}
        _ => return Err("Expected serve or bookkeeping"),
    }
    let cores =
        physical_cores().ok_or("Could not read the effective Linux physical core allocation")?;
    let workers = env::var("AXUM_TOKIO_THREADS")
        .ok()
        .and_then(|value| value.parse::<usize>().ok())
        .filter(|workers| *workers > 0)
        .ok_or("A positive AXUM_TOKIO_THREADS is required")?;
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(workers)
        .enable_all()
        .build()
        .map_err(|_| "Tokio startup failed")?
        .block_on(serve(cores))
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
