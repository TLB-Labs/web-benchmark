mod activity;
mod app;
mod auth;
mod clock;
mod controllers;
mod directory;
mod jobs;
mod migration;
mod models;
mod notifications;
mod objects;
mod problem;
mod reports;
mod repository;
mod responses;
mod wire;
mod work;

use std::{env, process::ExitCode};

use loco_rs::{
    app::Hooks,
    boot::{self, ServeParams, StartMode},
    environment::{self, Environment},
};

async fn run() -> Result<(), &'static str> {
    let environment = Environment::from(environment::resolve_from_env());
    if environment != Environment::Production {
        return Err("LOCO_ENV must be production");
    }
    match env::args().nth(1).as_deref() {
        Some("bookkeeping") => app::bookkeeping(&environment)
            .await
            .map_err(|_| "Bookkeeping failed"),
        Some("queue-inspect") => app::queue_inspect(&environment)
            .await
            .map_err(|_| "Queue inspection failed"),
        Some(command @ ("serve" | "work")) => {
            let config = app::App::load_config(&environment)
                .await
                .map_err(|_| "Configuration failed")?;
            loco_rs::logger::init::<app::App>(&config.logger)
                .map_err(|_| "Logging setup failed")?;
            let mode = if command == "work" {
                StartMode::WorkerOnly { tags: Vec::new() }
            } else {
                StartMode::ServerOnly
            };
            let boot = app::App::boot(mode, &environment, config)
                .await
                .map_err(|_| "Loco startup failed")?;
            if command == "work" {
                return jobs::run(&boot.app_context)
                    .await
                    .map_err(|_| "Queue worker failed");
            }
            let config = &boot.app_context.config.server;
            let params = ServeParams {
                binding: config.binding.clone(),
                port: config.port,
            };
            boot::start::<app::App>(boot, params, true)
                .await
                .map_err(|_| "HTTP server failed")
        }
        _ => Err("Expected serve, work, bookkeeping or queue-inspect"),
    }
}

#[tokio::main]
async fn main() -> ExitCode {
    match run().await {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            // Don't print framework startup errors that could carry connection settings.
            eprintln!("{{\"level\":\"ERROR\",\"message\":\"{error}\"}}");
            ExitCode::FAILURE
        }
    }
}
