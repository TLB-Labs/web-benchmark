# Recommended production stack: Axum

Research for [ticket #6](https://github.com/TLB-Labs/web-benchmark/issues/6). Checked 2026-12-02.

Versions and release dates come from the crates.io API on that date. Each version in the tables links to its crates.io page, where the date and dependency list can be checked.

## Summary

- **Axum is an HTTP routing library, not a full stack.** The README describes it as ["an HTTP routing and request-handling library"](https://github.com/tokio-rs/axum/blob/axum-v0.8.9/axum/README.md). It officially recommends nothing for the ORM, jobs, storage, password hashing or authorisation. Its examples are the nearest thing to guidance, and they pin old versions. So every choice below it is an ecosystem choice, and the entry must disclose that.
- **Stable: axum 0.8.9 (2026-04-14). Dev: 0.9 on `main`.** Use 0.8.9 for `stable`.
- **Suggested stack:** Rust 1.100.1, Tokio 1.53.x LTS or 1.54.1, axum 0.8.9, tower-http 0.7.1, SQLx 0.9.1 with SQLx migrations, garde 0.23.0 or validator 0.21.0, argon2 0.6.0, sessions or JWT (ticket #12 decides), permission checks in application code, apalis 1.3.0, object_store 0.14.2, redis 1.8.3 with `ConnectionManager`, tracing JSON logs, `distroless/cc-debian13`. The suggestion is a judgement; the evidence per layer is below.
- **Open choices:** SQLx or SeaORM 2.0; sessions or JWT; garde or validator; Redis or PostgreSQL job queue; object_store or the AWS SDK; whether tenant isolation is also enforced by PostgreSQL row-level security.
- **Risks:** the Rust stack moved a lot in 2026 (SQLx 0.9, SeaORM 2.0, apalis 1.0, utoipa 6, jsonwebtoken 12). Some glue crates lag behind.

I ran no code. The set below has **not** been compiled together; compatibility statements come from published dependency requirements.

## Framework and server

| Crate | Version | Released | MSRV | Notes |
|---|---|---|---|---|
| [axum](https://crates.io/crates/axum/0.8.9) | 0.8.9 | 2026-04-14 | 1.80 | newest release; no 0.9 pre-release on crates.io |
| [axum-extra](https://crates.io/crates/axum-extra/0.12.6) | 0.12.6 | 2026-04-14 | 1.80 | typed headers, cookies |
| [tokio](https://crates.io/crates/tokio/1.54.1) | 1.54.1 | 2026-10-21 | 1.85 | LTS lines below |
| [hyper](https://crates.io/crates/hyper/1.13.0) | 1.13.0 | 2026-11-23 | 1.63 | under axum |
| [tower](https://crates.io/crates/tower/0.5.3) | 0.5.3 | 2026-01-12 | 1.64 | |
| [tower-http](https://crates.io/crates/tower-http/0.7.1) | 0.7.1 | 2026-08-31 | 1.65 | 0.6.11 is the last 0.6 (2026-05-18) |
| Rust | 1.100.1 | [2026-11-25 build](https://static.rust-lang.org/dist/channel-rust-stable.toml) | | [release](https://github.com/rust-lang/rust/releases/tag/1.100.1) |

**Channels.** `main` (commit [`216d1ae`](https://github.com/tokio-rs/axum/commit/216d1aebdd00e94fcd0ca0af8561dcdc42a899de), 2026-11-29) says it [contains breaking changes towards 0.9](https://github.com/tokio-rs/axum/blob/216d1aebdd00e94fcd0ca0af8561dcdc42a899de/axum/README.md). Its [0.9 milestone](https://github.com/tokio-rs/axum/milestones) had 1 open and 14 closed issues. I found no release date. The [`v0.8.x` branch](https://github.com/tokio-rs/axum/blob/d6a9fe6bfef50049239ce756c29195d188543a2c/axum/CHANGELOG.md) holds one unreleased fix.

**Server behaviour that affects results:**

- `axum::serve` 0.8.9 ["is intentionally simple and doesn't support any configuration"](https://docs.rs/axum/0.8.9/axum/fn.serve.html) and points to hyper or hyper-util for more.
- 0.8.9 does not set `TCP_NODELAY`. The documented way is [`ListenerExt::tap_io`](https://docs.rs/axum/0.8.9/axum/serve/trait.ListenerExt.html). The unreleased [0.9 changelog](https://github.com/tokio-rs/axum/blob/216d1aebdd00e94fcd0ca0af8561dcdc42a899de/axum/CHANGELOG.md) turns it on by default. Every Axum version we run should state its setting.
- 0.8.9 builds its connection handler [with no timer](https://github.com/tokio-rs/axum/blob/axum-v0.8.9/axum/src/serve/mod.rs), and hyper's header read timeout ["requires a Timer"](https://github.com/hyperium/hyper/blob/v1.13.0/src/server/conn/http1.rs). So there is no slow-header timeout by default. 0.9 adds one (changelog above).
- Request bodies are limited to [2 MB by default](https://docs.rs/axum/0.8.9/axum/extract/struct.DefaultBodyLimit.html); upload routes must change that.
- Graceful shutdown: the [official example](https://github.com/tokio-rs/axum/blob/axum-v0.8.9/examples/graceful-shutdown/src/main.rs) handles Ctrl+C and SIGTERM, with `TraceLayer` and a 10 s `TimeoutLayer`.
- Middleware: the docs recommend [`tower::ServiceBuilder`](https://docs.rs/axum/0.8.9/axum/middleware/index.html) and list trace, CORS, compression, request-id and timeout layers as commonly used.

**Workers.** One process with Tokio's multi-thread runtime. Workers default to [`available_parallelism`](https://docs.rs/tokio/1.54.1/tokio/runtime/struct.Builder.html), overridable with `TOKIO_WORKER_THREADS` or `worker_threads`. The std docs say it can [overcount on Linux only when the affinity mask or cgroup quota cannot be queried](https://doc.rust-lang.org/std/thread/fn.available_parallelism.html), which implies core caps change it automatically. They also list undercounting cases, so log the value at start-up. Tokio says to use an LTS line when fixing a minor version: [1.51.x until March 2027, 1.53.x until September 2027](https://github.com/tokio-rs/tokio/blob/tokio-1.54.1/README.md). The newest 1.53 patch is [1.53.3](https://crates.io/crates/tokio/1.53.3) (2026-10-13).

**Build profile.** Cargo's release defaults are [`opt-level=3`, `lto=false`, `codegen-units=16`](https://doc.rust-lang.org/cargo/reference/profiles.html). I found no Axum guidance on LTO or allocators. Changing them is a tuning decision for ticket #16.

## Data access, migrations and pooling

| Option | Version | Released | MSRV |
|---|---|---|---|
| [sqlx](https://crates.io/crates/sqlx/0.9.1) / [sqlx-cli](https://crates.io/crates/sqlx-cli/0.9.1) | 0.9.1 | 2026-11-18 | 1.94 |
| [sea-orm](https://crates.io/crates/sea-orm/2.0.4) / [sea-orm-migration](https://crates.io/crates/sea-orm-migration/2.0.4) | 2.0.4 | 2026-09-27 | 1.94 |
| [diesel](https://crates.io/crates/diesel/2.4.0) + [diesel-async](https://crates.io/crates/diesel-async/0.10.0) | 2.4.0 + 0.10.0 | 2026-11-13 | 1.88 |
| [tokio-postgres](https://crates.io/crates/tokio-postgres/0.7.18) + [deadpool-postgres](https://crates.io/crates/deadpool-postgres/0.15.0) | 0.7.18 + 0.15.0 | 2026-06-12, 2026-12-02 | 1.85 |

There is more than one credible choice, and no official ranking:

- Axum's [0.8.9 examples](https://github.com/tokio-rs/axum/tree/axum-v0.8.9/examples) cover SQLx, Diesel, diesel-async and tokio-postgres. SeaORM is not there, but SeaORM publishes its own [Axum example](https://github.com/SeaQL/sea-orm/tree/2.0.4/examples/axum_example).
- **SQLx (suggested):** not an ORM, by its own [README](https://github.com/transact-rs/sqlx/blob/v0.9.1/README.md). Queries are SQL, optionally checked against a database at compile time. Builds without a database need [`cargo sqlx prepare`](https://github.com/transact-rs/sqlx/blob/v0.9.1/sqlx-cli/README.md) output committed. Version 0.9 requires `&'static str` or an explicit [`AssertSqlSafe`](https://github.com/transact-rs/sqlx/blob/v0.9.1/CHANGELOG.md) wrapper, so dynamic filters need care. The repository moved to [`transact-rs/sqlx`](https://github.com/transact-rs/sqlx).
- **SeaORM 2.0:** built on SQLx 0.9. The nearest equivalent to Eloquent, Doctrine or the Django ORM: relations, [loaders that avoid N+1 queries](https://github.com/SeaQL/sea-orm/blob/2.0.4/README.md), generated entities, and [RBAC via a restricted connection](https://github.com/SeaQL/sea-orm/blob/2.0.4/CHANGELOG.md). A fair choice if the comparison should be ORM to ORM.
- **Diesel:** [diesel-async is now in the main Diesel repository](https://github.com/diesel-rs/diesel/tree/v2.4.0/diesel_async).

**Migrations.** SQLx: SQL files via [`sqlx migrate`](https://github.com/transact-rs/sqlx/blob/v0.9.1/sqlx-cli/README.md) or embedded with [`migrate!`](https://github.com/transact-rs/sqlx/blob/v0.9.1/src/macros/mod.rs), [locked by default](https://github.com/transact-rs/sqlx/blob/v0.9.1/sqlx-core/src/migrate/migrator.rs). SeaORM: [its own migration crate](https://www.sea-ql.org/SeaORM/docs/migration/setting-up-migration/), in Rust or raw SQL. Both track applied migrations in their own table, so a shared schema (ticket #13) would work with either.

**Pooling.** SQLx and SeaORM share SQLx's pool. Its [defaults](https://github.com/transact-rs/sqlx/blob/v0.9.1/sqlx-core/src/pool/options.rs): 10 max, 0 min, 30 s acquire timeout, 10 min idle, 30 min lifetime, fair queue, and a liveness ping before each acquire. The source calls this suitable for "testing or light-duty applications" and says production will "want to set a higher limit". It gives no formula, and Axum's example uses 5. Two consequences:
- The pool size has to be fixed by our own rule for all entries.
- The ping adds a database round trip to each acquire of an idle connection. It can be turned off with `test_before_acquire(false)`; SeaORM also offers [`test_before_acquire_if_idle_for`](https://github.com/SeaQL/sea-orm/blob/2.0.4/src/database/mod.rs). Decide and disclose.

SQLx also caches prepared statements per connection and [warns about PgBouncer](https://github.com/transact-rs/sqlx/blob/v0.9.1/FAQ.md).

**Tenant isolation.** None of the crates above claim built-in tenant scoping in the docs I read. SQLx's ["multi-tenant" example](https://github.com/transact-rs/sqlx/tree/v0.9.1/examples/postgres/multi-tenant) is about one schema per crate, not customer tenants. The credible options are:
- an extractor that yields the tenant, with explicit `tenant_id` conditions; or
- PostgreSQL row-level security with transaction-local [`set_config(..., true)`](https://www.postgresql.org/docs/current/functions-admin.html). Table owners [bypass it unless `FORCE ROW LEVEL SECURITY` is set](https://www.postgresql.org/docs/current/ddl-rowsecurity.html), and it needs a transaction per request.

## Validation and API documentation

- Axum's [validator example](https://github.com/tokio-rs/axum/blob/axum-v0.8.9/examples/validator/src/main.rs) writes a small custom extractor around the `validator` crate. Its [manifest](https://github.com/tokio-rs/axum/blob/axum-v0.8.9/examples/validator/Cargo.toml) pins 0.18.1.
- [validator 0.21.0](https://crates.io/crates/validator/0.21.0) (2026-07-27) and [garde 0.23.0](https://crates.io/crates/garde/0.23.0) (2026-05-23) are both credible. validator has more downloads and the official example; garde lists [context and self access](https://github.com/jprochazk/garde/blob/main/README.md) among its features.
- [axum-valid 0.25.0](https://crates.io/crates/axum-valid/0.25.0) (2026-06-30) supplies the extractors, but requires `validator ^0.20` and so **cannot use validator 0.21**. It does accept garde 0.23. A custom extractor, as in the official example, avoids it.
- OpenAPI, if wanted: [utoipa 6.0.0](https://crates.io/crates/utoipa/6.0.0) with [utoipa-axum 0.3.0](https://crates.io/crates/utoipa-axum/0.3.0) (both 2026-09-22). The alternative [aide](https://crates.io/crates/aide) has 0.15.1 stable and a 0.16 alpha.

## Authentication and password hashing

**Password hashing.** [argon2 0.6.0](https://crates.io/crates/argon2/0.6.0) (2026-08-27) defaults to Argon2id with [m=19 MiB, t=2, p=1](https://docs.rs/argon2/0.6.0/argon2/struct.Params.html), which equals [OWASP's minimum](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html). [bcrypt 0.19.3](https://crates.io/crates/bcrypt/0.19.3) (2026-07-27) exists if parity demands it; OWASP limits bcrypt to legacy systems. Hashing is CPU work. Tokio says to run such work in [`spawn_blocking` with a semaphore](https://docs.rs/tokio/1.54.1/tokio/task/fn.spawn_blocking.html), because the blocking pool defaults to [512 threads](https://docs.rs/tokio/1.54.1/tokio/runtime/struct.Builder.html) with an unbounded queue.

**Tokens or sessions.** Both are credible:

- **JWT:** the [official example](https://github.com/tokio-rs/axum/blob/axum-v0.8.9/examples/jwt/src/main.rs) uses an extractor with `axum-extra` typed headers and `jsonwebtoken` ([pinned at 9.3](https://github.com/tokio-rs/axum/blob/axum-v0.8.9/examples/jwt/Cargo.toml)). Current is [jsonwebtoken 12.0.0](https://crates.io/crates/jsonwebtoken/12.0.0) (2026-11-13). One of two [crypto backends](https://github.com/Keats/jsonwebtoken/blob/master/README.md) must be chosen. Its [changelog](https://github.com/Keats/jsonwebtoken/blob/master/CHANGELOG.md) lists fixes for empty HMAC keys and claim type confusion; [both have advisories dated 2026-11-13](https://github.com/Keats/jsonwebtoken/security/advisories). Do not copy the example's version.
- **Server sessions:** [tower-sessions 0.15.0](https://crates.io/crates/tower-sessions/0.15.0) (2026-02-01) with [axum-login 0.19.0](https://crates.io/crates/axum-login/0.19.0) (2026-11-21). Stores: [Redis 0.17.0](https://crates.io/crates/tower-sessions-redis-store/0.17.0) (2026-11-17) or [SQLx 0.16.0](https://crates.io/crates/tower-sessions-sqlx-store/0.16.0) (2026-11-11). All four require compatible versions. The Redis store uses `fred`, so the entry would carry two Redis clients, and [fred's last release is 10.1.0 (2025-02-27)](https://crates.io/crates/fred/10.1.0). tower-sessions [encourages writing your own store](https://github.com/maxcountryman/tower-sessions/blob/main/README.md).

## Authorisation

No Axum recommendation. Options:

- **Application code (suggested for a small fixed role set):** an extractor or [`from_extractor` middleware](https://docs.rs/axum/0.8.9/axum/middleware/index.html), plus checks in handlers.
- **axum-login:** [user and group permissions](https://github.com/maxcountryman/axum-login/blob/main/README.md) via `AuthzBackend`.
- **[casbin 2.20.0](https://crates.io/crates/casbin/2.20.0)** (2026-02-04): supports [RBAC with domains/tenants](https://github.com/apache/casbin-rs/blob/master/README.md). [axum-casbin 1.3.0](https://crates.io/crates/axum-casbin/1.3.0) (2025-07-13) requires axum 0.8.
- **[cedar-policy 4.15.0](https://crates.io/crates/cedar-policy/4.15.0)** (2026-11-16): a [policy language engine](https://github.com/cedar-policy/cedar/blob/main/README.md) for RBAC and ABAC.

## Background jobs

| Option | Version | Released | Backend |
|---|---|---|---|
| [apalis](https://crates.io/crates/apalis/1.3.0) + [apalis-redis](https://crates.io/crates/apalis-redis/1.2.0) | 1.3.0 + 1.2.0 | 2026-11-28, 2026-11-22 | Redis (redis-rs ^1.8.1) |
| [apalis](https://crates.io/crates/apalis/1.3.0) + [apalis-postgres](https://crates.io/crates/apalis-postgres/1.2.0) | 1.3.0 + 1.2.0 | same | PostgreSQL (SQLx ^0.9) |
| [graphile_worker](https://crates.io/crates/graphile_worker/0.15.0) | 0.15.0 | 2026-11-24 | PostgreSQL (SQLx ^0.9) |

- **apalis (suggested):** retries, scheduling, unique jobs and tower middleware, per its [README](https://github.com/apalis-dev/apalis/blob/main/apalis/README.md). Both backends document [heartbeat and re-queueing of orphaned jobs](https://github.com/apalis-dev/apalis-redis/blob/main/README.md). It only reached 1.0 on [2026-10-12](https://crates.io/crates/apalis/1.0.0), so it is young.
- **PostgreSQL or Redis is a real choice.** apalis-postgres can [push jobs inside the caller's SQLx transaction](https://github.com/apalis-dev/apalis-postgres/blob/main/README.md), which avoids losing a job between commit and enqueue. It also adds load to the database, so it changes what the benchmark measures.
- graphile_worker is the main alternative: [priorities, queues, retries, cron](https://github.com/leo91000/graphile_worker_rs/blob/main/README.md). [fang 0.11.0](https://crates.io/crates/fang/0.11.0) still requires SQLx 0.8, and [underway](https://crates.io/crates/underway/0.2.0) and [sqlxmq](https://crates.io/crates/sqlxmq/0.6.0) last released in mid-2025.

Run workers as a separate process or container from the same image. That is my suggestion, not a documented rule.

## S3-compatible storage

- **[object_store 0.14.2](https://crates.io/crates/object_store/0.14.2)** (2026-09-15, Apache Arrow): [used by crates.io](https://docs.rs/object_store/0.14.2/object_store/). It has [custom endpoints and path-style requests by default](https://docs.rs/object_store/0.14.2/object_store/aws/struct.AmazonS3Builder.html) and [presigned URLs](https://docs.rs/object_store/0.14.2/object_store/signer/trait.Signer.html).
- **[aws-sdk-s3 1.163.0](https://crates.io/crates/aws-sdk-s3/1.163.0)** (2026-11-29, MSRV 1.94.1): first-party and full API. Self-hosted stores may need [`force_path_style`](https://docs.rs/aws-sdk-s3/1.163.0/aws_sdk_s3/config/struct.Builder.html), and AWS SDKs send [checksums by default (`WHEN_SUPPORTED`)](https://docs.aws.amazon.com/sdkref/latest/guide/feature-dataintegrity.html). Check the chosen server accepts them.
- [rust-s3 0.39.0](https://crates.io/crates/rust-s3/0.39.0) (2026-12-01) is a third option.

Suggested: object_store. The operations we need are few. Uploads stream through Axum's [multipart example](https://github.com/tokio-rs/axum/tree/axum-v0.8.9/examples/multipart-form) pattern, or go direct with presigned URLs.

## Redis

[redis 1.8.3](https://crates.io/crates/redis/1.8.3) (2026-11-23; [2.0.0-rc.4 exists](https://github.com/redis-rs/redis-rs/releases)). Its [README](https://github.com/redis-rs/redis-rs/blob/redis-1.8.3/README.md) says async connections need no pool unless blocking commands are used, and recommends `ConnectionManager` for reconnection. Axum's [example](https://github.com/tokio-rs/axum/blob/axum-v0.8.9/examples/tokio-redis/Cargo.toml) instead uses a bb8 pool on redis 0.27. Follow the current client docs: one cloned `ConnectionManager`, and a separate connection for blocking commands.

## Logging and telemetry

- [tracing 0.1.44](https://crates.io/crates/tracing/0.1.44) (2025-12-18), [tracing-subscriber 0.3.23](https://crates.io/crates/tracing-subscriber/0.3.23) (2026-03-13) and `TraceLayer`, as in the [official example](https://github.com/tokio-rs/axum/blob/axum-v0.8.9/examples/tracing-aka-logging/src/main.rs). The [JSON formatter](https://docs.rs/tracing-subscriber/0.3.23/tracing_subscriber/fmt/format/struct.Json.html) is "intended for production use". Request ids: the [request-id example](https://github.com/tokio-rs/axum/tree/axum-v0.8.9/examples/request-id).
- Log level and writer affect results. The examples default to `debug`; production should use `info`. [tracing-appender 0.2.5](https://crates.io/crates/tracing-appender/0.2.5) (2026-04-17) writes off-thread but [drops lines when full by default](https://github.com/tokio-rs/tracing/blob/main/tracing-appender/src/non_blocking.rs), so it needs a fairness rule.
- Optional: [tracing-opentelemetry 0.34.0](https://crates.io/crates/tracing-opentelemetry/0.34.0) with [opentelemetry 0.33.1](https://crates.io/crates/opentelemetry/0.33.1), or [axum-prometheus 0.10.1](https://crates.io/crates/axum-prometheus/0.10.1).

## Container image

- Build: the official image [`rust:1.100.1-slim-trixie`](https://hub.docker.com/_/rust). Docker's page for it shows a [multi-stage build onto `debian:*-slim`](https://github.com/docker-library/docs/blob/master/rust/content.md).
- Runtime: [`gcr.io/distroless/cc-debian13:nonroot`](https://github.com/GoogleContainerTools/distroless/blob/main/README.md). Distroless's own [Rust example](https://github.com/GoogleContainerTools/distroless/blob/main/examples/rust/Dockerfile) uses `cc-debian13`, and the image supplies [glibc and libgcc](https://github.com/GoogleContainerTools/distroless/blob/main/cc/README.md). `debian:trixie-slim` is the equally credible choice if a shell is wanted.
- Alpine builds use musl. I found no Axum statement for or against musl, and the allocator difference is a performance question I did not test.
- Distroless tags move, so pin a digest. On 2026-12-02 `cc-debian13:nonroot` was `sha256:29ee70762214fe8190cea04ef1c0a84a8365879e047ce8f911ae5a5ab2355fa2`.
- Axum 0.8.9 ships no Dockerfile.

## Compatibility notes

Read from crates.io dependency lists:

- Highest MSRV in the suggested set is SQLx's 1.94 (1.94.1 with aws-sdk-s3); Rust 1.100.1 covers both.
- On SQLx ^0.9: sea-orm 2.0.4, apalis-postgres 1.2.0, graphile_worker 0.15.0, tower-sessions-sqlx-store 0.16.0.
- `fred` (session store) and `redis` (apalis-redis) are separate clients.
- I did not test `tower-http` 0.7 alongside axum 0.8.9's optional `^0.6.8`; they may both be compiled. axum-prometheus 0.10.1 already combines axum ^0.8 with tower-http ^0.7.

## Not verified

- No build, lockfile or run. No performance claims checked.
- Axum's former [ECOSYSTEM.md](https://github.com/tokio-rs/axum/blob/axum-v0.8.9/ECOSYSTEM.md), a self-submitted list, was [removed from `main` on 2026-04-27](https://github.com/tokio-rs/axum/commit/9f4d52e). Listing was never an endorsement.
- README links on `main`/`master` can change.
- [Loco 1.3.1](https://github.com/loco-rs/loco/releases/tag/v1.3.1) (2026-11-06) is a Rails-like framework on Axum that bundles most of these layers. I did not assess it, because the map's entry is Axum itself.
