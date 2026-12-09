mod auth;
mod clock;
mod directory;
mod jobs;
mod models;
mod objects;
mod problem;
mod registration;
mod wire;
mod work;

use std::{env, time::Duration};

use laravel::auth::Authenticate;
use laravel::http::Response;
use laravel::http::middleware::{ConvertEmptyStringsToNull, TrimStrings};
use laravel::routing::Router;
use laravel::{Application, Result, db, foundation::ApplicationBuilder};

use crate::directory::{memberships, organisations, roles};
use crate::problem::{Problem, empty};

pub fn configure() -> ApplicationBuilder {
    let bindings = [
        ("WB_DATABASE_URL", "DATABASE_URL"),
        ("WB_LISTEN_HOST", "SERVER_HOST"),
        ("WB_LISTEN_PORT", "SERVER_PORT"),
    ]
    .into_iter()
    .filter_map(|(from, to)| env::var(from).ok().map(|value| (to, value)));
    Application::configure()
        .with_envs(bindings)
        .with_routing(|routing, _| {
            routing.api_prefix("").api(api_routes);
        })
        .with_config(|config, env| {
            objects::configure(config, env);
            config.queue.failed = laravel::config::queue::FailedJobs::Discard;
        })
        .with_middleware(|middleware, _| {
            // Parent references have canonical wire forms, including in multipart input.
            middleware.replace(TrimStrings::except(["parentType", "parentId"]));
            middleware.replace(ConvertEmptyStringsToNull::except([
                "parentType",
                "parentId",
            ]));
        })
        .with_ticks(jobs::ticks)
        .with_migrations(db::migrations!("database/migrations"))
        .with_errors(problem::configure)
}

fn api_routes(routes: &mut Router) {
    routes.get("/_bench/live", live);
    routes.get("/_bench/ready", ready);
    routes.post("/register", registration::register);
    routes.post("/session", auth::sign_in);
    routes
        .middleware(Authenticate::via::<auth::BearerTokens>())
        .group(|routes| {
            routes.delete("/session", auth::sign_out);
            routes.get("/me", auth::me);
            routes.get("/me/memberships", memberships::mine);
            routes
                .prefix("/organisations/{organisationId}")
                .group(|routes| {
                    routes.get("/", organisations::show);
                    routes.patch("/", organisations::patch);
                    routes.get("/memberships", memberships::index);
                    routes.post("/memberships", memberships::create);
                    routes.patch("/memberships/{membershipId}", memberships::patch);
                    routes.get("/roles", roles::index);
                    routes.post("/roles", roles::create);
                    routes.patch("/roles/{roleId}", roles::patch);
                    routes.delete("/roles/{roleId}", roles::delete);
                    work::routes(routes);
                });
        });
    routes.fallback(not_found);
}

async fn live() -> Response {
    empty(204)
}

async fn ready() -> Result<Response> {
    let checks = async {
        db::query!("SELECT 1 FROM users LIMIT 0")
            .select()
            .await
            .map_err(|_| Problem::Unavailable)?;
        objects::probe().await
    };
    tokio::time::timeout(Duration::from_millis(750), checks)
        .await
        .map_err(|_| Problem::Unavailable)??;
    Ok(empty(204))
}

async fn not_found() -> Result<Response> {
    Err(Problem::NotFound.into())
}
