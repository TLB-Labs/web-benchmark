# Recommended production stack: Loco

Research for [ticket #26](https://github.com/TLB-Labs/web-benchmark/issues/26). Checked 2026-12-02. Compared with the [Axum findings](https://github.com/TLB-Labs/web-benchmark/blob/research/stacks-axum/docs/research/stacks-axum.md).

Loco source and docs links are pinned to commit [`34fe822`][c], the commit recorded inside the published 1.4.0 crate. Versions and dates are from the crates.io API. I built and ran nothing.

## Summary

- **Use loco-rs 1.4.0** ([2026-11-30][crate], Rust 1.94+, Apache-2.0), channel `stable`. It is on crates.io only: there is [no v1.4.0 GitHub release][rel] or git tag, so pin the crate version or commit `34fe822`. 1.0.0 was published on [2026-07-29][v1], so the stable line is four months old.
- **Loco is Axum 0.8 with the decisions made.** It says it ["is Axum, with a layer of default decisions"][axumdoc]. First-party: SeaORM models and migrations, validation extractors, JWT, API-key and session auth, Argon2id, jobs, scheduler, storage, cache, logging, config, CLI, test helpers, Dockerfile generator and opt-in tenant scoping.
- **Same core versions as the Axum entry where it matters.** The lockfile shipped in the 1.4.0 crate has axum 0.8.9, SeaORM 2.0.4 and SQLx 0.9.1. It is behind on tower-http (0.6 against 0.7.1), axum-extra (0.10 against 0.12.6), validator (0.20 against 0.21) and argon2 (0.5 against 0.6).
- **Missing:** authorisation (roles, policies), automatic tenant scoping, row-level security, rate limiting, metrics or OpenTelemetry. I found no soft deletes or activity log.
- **Defaults that would distort a benchmark:** 500 ms pool acquire and idle timeouts, request logging on, two job workers per process, 1 s polling on empty queues, Redis jobs with no automatic retry, Argon2 run on the async thread, and a Dockerfile whose builder and runtime use different Debian releases.
- **Main open choices:** PostgreSQL or Redis queue; JWT, API key or server session; which defaults we change and disclose.

## Versions, and what it pins compared with the Axum entry

The manifest gives ranges, not exact pins. "Lockfile" is the `Cargo.lock` inside the [published crate][crate]; an application resolves its own lockfile and could get newer compatible versions.

| Crate | 1.4.0 requires | Lockfile | Axum entry | Difference |
|---|---|---|---|---|
| axum | [`0.8.1`][cargo] | 0.8.9 | 0.8.9 | none |
| axum-extra | [`0.10`][cargo] | [0.10.3](https://crates.io/crates/axum-extra/0.10.3) (2025-09-30) | 0.12.6 | two lines behind |
| tokio | [`1.45`][cargo] | 1.54.1 | 1.53.x LTS or 1.54.1 | our choice |
| hyper | via axum | 1.13.0 | 1.13.0 | none |
| tower-http | [`0.6.8`][cargo] | [0.6.11](https://crates.io/crates/tower-http/0.6.11) (2026-05-18) | 0.7.1 | behind; a move is [requested][i1902] |
| SeaORM, sea-orm-migration | [`2.0`][cargo] | [2.0.4](https://crates.io/crates/sea-orm/2.0.4) (2026-09-27) | 2.0.4 (option) | none; here it is the default |
| SQLx | [`0.9`][cargo] | [0.9.1](https://crates.io/crates/sqlx/0.9.1) (2026-11-18) | 0.9.1 (suggested) | none |
| validator | [`0.20.0`][cargo] | [0.20.0](https://crates.io/crates/validator/0.20.0) (2025-01-20) | 0.21.0 or garde | behind |
| argon2 | [`0.5`][cargo] | [0.5.3](https://crates.io/crates/argon2/0.5.3) (2024-01-20) | 0.6.0 | behind |
| redis | [`1`][cargo] | 1.8.3 | 1.8.3 | none; cache adds [bb8-redis 0.26](https://crates.io/crates/bb8-redis/0.26.0) |
| S3 client | [opendal `0.58.1`][cargo] | [0.58.2](https://crates.io/crates/opendal/0.58.2) (2026-08-20) | object_store 0.14.2 | different library; [0.59.5](https://crates.io/crates/opendal/0.59.5) exists |
| JWT | own code on hmac/sha2 | | jsonwebtoken 12 | different code |

Rust: MSRV is [1.94][cargo], so the Axum entry's 1.100.1 can be used. `master` was one commit ahead of 1.4.0 on 2026-12-02, and it [changes the website](https://github.com/loco-rs/loco/commit/40833bf130248100e069ba17a26f7381ed08ac24), so there is no meaningful `dev` channel today. I found no 1.5 pre-release on crates.io.

**Stability.** Minor releases break source compatibility: [1.3.0 and 1.4.0 both list breaking changes][changelog]. 1.4.0 also fixes a [path escape in the local storage driver introduced in 1.3.0][changelog], another reason not to use 1.3.x. The [FAQ][faq] says 1.0 is the first stable release and that "most of Loco is glue code around Axum, SeaORM, and other stable frameworks". A `cargo audit` notice for the unmaintained [`unsafe-libyaml`][i1859] is an open issue; its report says no vulnerability is attached.

## What it adds on top of Axum

Loco's own list, from [Coming from Axum][axumdoc]: background jobs with three queue backends, a scheduler and task runner, SeaORM with generators, the `cargo loco` CLI, JWT and API-key extractors, and cache and storage abstractions. It also supplies an `AppContext` state type, YAML configuration per environment, and a middleware stack. Handlers remain ordinary Axum handlers, and existing Axum routers can be [mounted unchanged][axumdoc].

Differences from the suggested Axum entry that matter to a comparison:

- **Server:** Loco calls [`axum::serve`][app] with graceful shutdown on Ctrl+C or SIGTERM. The Axum findings on 0.8.9 (no `TCP_NODELAY`, no header timeout) therefore apply, because [`serve_router`][app] sets neither. `Hooks::serve` can be overridden.
- **Middleware on by default** (read from [the stack][mw]): 2 MB body limit, panic catching, ETag comparison, request logging and request id. Off by default: CORS, compression, timeout, secure headers, remote IP, forgery protection. The [ETag layer][etag] only compares an ETag a handler already set; it does not hash bodies. The catalog warns that [writing a middleware key without `enable: true` turns it off][mwdoc].
- **Health routes** include [`/_readiness`][mon], which checks the database, queue and cache.

## Layer by layer

### Data access, migrations, pooling

- **First-party:** [SeaORM 2.0][flags] is the only integrated ORM (feature `with-db`, default). The documented path is [generated entities, models and migrations][addmodel], with a [condition DSL][query] and pagination. Migrations use sea-orm-migration through Loco's [schema DSL][schema]. Raw SQLx or another crate is possible but is not the documented path. So, unlike Axum, the ORM is not an open choice for an idiomatic entry.
- **Migrations at boot:** the [generated production config][prod] defaults `auto_migrate` to `true` and says to turn it off with more than one instance. The [config type's docs][dbcfg] say to keep it off in production. Use `DB_AUTO_MIGRATE=false` and a separate migrate step.
- **Pool:** the [generated production file][prod] defaults to max 10, min 1, `connect_timeout` 500 ms and `idle_timeout` 500 ms. Loco passes these [straight to SeaORM][connect], and SeaORM 2.0.4 maps [`connect_timeout` onto SQLx's *acquire* timeout](https://github.com/SeaQL/sea-orm/blob/2.0.4/src/driver/sqlx_common.rs). Two inferences, both untested:
  - A request waiting over 500 ms for a connection fails. SQLx's default is 30 s.
  - Connections idle for 500 ms become eligible for closing (SQLx default: [10 minutes](https://github.com/transact-rs/sqlx/blob/v0.9.1/sqlx-core/src/pool/options.rs)), so light load can churn connections.

  There is no formula or sizing guidance beyond a comment that a pool of 1 serialises requests. The liveness ping stays on, because [Loco does not change it][connect] and SeaORM defaults it [to true](https://github.com/SeaQL/sea-orm/blob/2.0.4/src/database/mod.rs). There is no YAML key for it in the [database config][dbcfg].
- **A second pool:** a PostgreSQL queue opens [its own pool][pg], default [max 20][queuecfg], and it is [created at boot][boot] in every process, including server-only ones. Any database connection budget must count both.

### Multi-tenancy

First-party but opt-in and manual. Feature [`multi-tenancy`][tenancy] (since [1.2.0][changelog]) adds `TenantEntity`, `.in_tenant(id)` and `.set_tenant(id)`. The docs state that these do not scope queries automatically, do not scope joins, do not install row-level security, and give no membership or role management. A normal `.update()` is scoped only by primary key, so writes must use the scoped bulk builders. This is closer to explicit conditions than to a Laravel global scope. Row-level security would be our own addition.

### Validation

First-party: [six extractors][validate] over `validator`, for JSON, form and query input. The `*WithMessage` versions return field errors. Failures are **always HTTP 400**; if our API contract wants 422, we need our own mapping. Custom rules implement `ValidatorTrait`.

### Authentication and password hashing

More than one first-party choice:

| Option | Feature | Notes |
|---|---|---|
| [JWT][jwt] | `auth` (default) | HS512 by default, [own implementation][jwtsrc]; generated expiry [7 days][prod]. `JWT` checks claims only; `JWTWithUser` also runs a user query |
| [API key][apikey] | `with-db` (default) | looks up a per-user key; needs no JWT config. The documented example compares the column directly, so hashing at rest would be our addition |
| [Sessions][authcfg] | `auth_session` | signed cookie, database or Redis store; the server-side stores can be revoked. The Redis store supports [a single node only][redissess] |
| OAuth2/OIDC | [`auth_oauth`][flags] | not needed here |

The REST template ships [user routes][jwt]: register, verify, login, forgot, reset, magic link. The third-party [loco-oauth2 0.5.0](https://crates.io/crates/loco-oauth2/0.5.0) requires loco-rs `^0.16.3`, so it does not accept 1.x.

**Hashing:** [`hash_password`][hash] is Argon2id with the argon2 crate's defaults, fixed in code with no config key. argon2 0.5.3's defaults are [m=19 MiB, t=2, p=1](https://docs.rs/argon2/0.5.3/argon2/struct.Params.html), the same as the Axum entry. **It is synchronous, and the generated [login handler][auth] calls it directly**, with no `spawn_blocking`. Hashing therefore occupies a Tokio worker thread. Tokio's docs [discuss `spawn_blocking` with a semaphore](https://docs.rs/tokio/1.54.1/tokio/task/fn.spawn_blocking.html) for CPU work. Wrap it or leave it as generated: a tuning decision that must match the Axum entry. One docs page also contradicts itself on whether hashing is feature-gated; the [source][hash] gates it on `auth`.

### Authorisation

**Missing.** I searched the source and docs and found no roles, policies or permission layer; the [tenancy guide][tenancy] calls permissions "application policy". Credible options are the same as for Axum: checks in application code (suggested), casbin or cedar. SeaORM 2.0's [RBAC](https://github.com/SeaQL/sea-orm/blob/2.0.4/CHANGELOG.md) exists, but Loco's docs do not cover it.

### Background jobs and scheduling

First-party, [three backends][queue], one `perform_later` API, selected by `queue.kind`. Docs call Redis lowest latency, and PostgreSQL good if it is already your database. Both are credible. Behaviour differs:

| | PostgreSQL | Redis |
|---|---|---|
| Feature | `worker` (default) | `worker_redis` |
| Claiming | [`FOR UPDATE SKIP LOCKED`][queue] | sorted set by priority |
| Automatic retries | [yes, off by default][worker] (`max_retries` 0, doubling backoff from 5 s) | [**not supported**; asking for them is an error][worker] |
| Unique jobs | [yes][pg] | [not implemented][redisq], so the [erroring default][worker] applies |
| Idle polling | [1 s default, configurable][queuecfg] | [1 s, hard-coded][redisq] |
| Finished-job cleanup | opt-in [`retention`][queue] | [not needed][queue] |

- **Enqueue inside the caller's transaction is not offered** by either backend: `perform_later` [takes the context][worker] and the PostgreSQL provider [inserts on its own pool][pg]. A job can be lost between commit and enqueue, unlike apalis-postgres in the Axum entry.
- Workers default to [2 per process][queuecfg]. Crashed jobs stay stuck unless the opt-in [`reaper`][queue] is set.
- Run a dedicated process with [`start --worker`][queue]. `--server-and-worker` shares one process. With the default `BackgroundQueue` mode and no queue, boot [fails rather than dropping jobs][worker].
- An [open pull request][p1919] describes `on_shutdown` running before in-flight requests drain in current releases. Relevant only if the application closes resources there.
- Scheduling is first-party: [cron or English expressions][sched], run as its own process or with `start --all`.

Suggested: PostgreSQL if retries or unique jobs are part of the specification, otherwise either. Redis would require hand-written retries.

### S3-compatible storage

First-party with feature `storage_aws_s3`, on OpenDAL. YAML accepts [bucket, region, endpoint and credentials][storcfg], so a self-hosted S3 store works by configuration; streaming and [presigned GET and PUT][storage] are included. With no `storage:` block, every operation [errors][storage]. Loco sets [no addressing-style option][aws], and OpenDAL uses path-style URLs [unless virtual-host style is enabled](https://github.com/apache/opendal/blob/v0.58.2/core/services/s3/src/backend.rs). Not tested against a real store.

### Redis

Cache is first-party: `cache_redis` with a [bb8 pool][rediscache] whose `max_size` is required. `Cache::clear()` runs [`FLUSHDB`][cache], so the cache and the queue need separate databases. The queue uses [multiplexed connections][redisq] instead, one per worker task. All share redis-rs 1.x, so unlike the Axum entry's session option there is one Redis client. With no `cache:` block the driver is `Null`: reads return nothing and [writes error][cache]. There is no first-party rate limiter; the docs only mention [adding a tower layer][addctl].

### Logging and telemetry

First-party on `tracing`. Generated production config is [`json` at `info`][prod] to stdout. Loco [limits events to its own modules and the app][logdoc] unless `RUST_LOG` or `override_filter` is set. The request logger is a [`TraceLayer` with an error-level span][logmw] that records method, URI, version, user agent and request id. I found no metrics or OpenTelemetry integration; `init_logger` can be [overridden][app]. SQL logging is off in the [generated production config][prod].

### Server and worker configuration

The generated binary uses plain [`#[tokio::main]`][main], so runtime threads follow the Axum findings (`available_parallelism`, `TOKIO_WORKER_THREADS`). The [production template][prod] binds `0.0.0.0:5150`. `LOCO_ENV` defaults to **development**, so [set `LOCO_ENV=production`][deploy], and run [`doctor --environment production`][deploy]. Missing secrets stop the boot. I found no LTO or allocator guidance; the [generated manifest][tmpl] sets no release profile.

### Container image

First-party: `cargo loco generate deployment docker`. The [template][docker] builds on `rust:1.94.0-slim` and runs on `debian:bookworm-slim`, as root (no `USER` line).

**Risk:** `rust:1.94.0-slim` is Debian trixie. Docker Hub reports the same digest, `sha256:f7bf1c26…`, for it and [`1.94.0-slim-trixie`](https://hub.docker.com/v2/repositories/library/rust/tags/1.94.0-slim-trixie). Trixie has [glibc 2.41](https://sources.debian.org/src/glibc/) and bookworm 2.36, so a binary that uses newer glibc symbols would not start. I did not build it, so failure is not confirmed. Use `rust:1.100.1-slim-trixie` with `distroless/cc-debian13` or `debian:trixie-slim`, as in the Axum entry, and disclose the change. Bundle `config/` with the binary, as the [deploy guide][deploy] says. The [template][docker] installs no CA certificates; S3 over TLS may need them (not tested).

## Suggested Loco entry

A judgement, not a Loco recommendation: loco-rs 1.4.0, Rust 1.100.1, default lockfile versions above; SeaORM with Loco migrations; `multi-tenancy` scoping; `validator` extractors; API key, JWT or Redis sessions as ticket #12 decides; built-in Argon2id; application-code authorisation; PostgreSQL queue with retries and reaper set; `storage_aws_s3`; `cache_redis`; JSON logs at `info`; separate server and worker processes; explicit pool sizes and timeouts. Generate with the [REST API template][wizard] and PostgreSQL, which [drops the unused SQLite driver][settings].

## Not verified

- No build, run, Docker build or performance claim. Pool timeout effects and the glibc risk are read from source.
- Whether a fresh application lockfile resolves exactly the versions above.
- "Not found" items are text searches of the 1.4.0 source and docs, which can miss features under another name.
- Why 1.4.0 has no git tag. It may simply not have been pushed yet.

[c]: https://github.com/loco-rs/loco/tree/34fe822243e8dff5420ac1afdde893e165e99b64
[crate]: https://crates.io/crates/loco-rs/1.4.0
[v1]: https://crates.io/crates/loco-rs/1.0.0
[rel]: https://github.com/loco-rs/loco/releases
[i1902]: https://github.com/loco-rs/loco/issues/1902
[i1859]: https://github.com/loco-rs/loco/issues/1859
[p1919]: https://github.com/loco-rs/loco/pull/1919
[cargo]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/Cargo.toml
[changelog]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/CHANGELOG.md
[faq]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/resources/faq.md
[axumdoc]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/explanation/coming-from-axum.md
[app]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/app.rs
[boot]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/boot.rs
[mw]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/controller/middleware/mod.rs
[mwdoc]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/reference/middleware.md
[etag]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/controller/middleware/etag.rs
[logmw]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/controller/middleware/logger.rs
[mon]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/controller/monitoring.rs
[flags]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/reference/feature-flags.md
[addmodel]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/how-to/add-model.md
[addctl]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/how-to/add-controller.md
[query]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/how-to/query-data.md
[schema]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/reference/schema-dsl.md
[prod]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/loco-new/base_template/config/production.yaml.t
[tmpl]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/loco-new/base_template/Cargo.toml.t
[main]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/loco-new/base_template/src/bin/main.rs.t
[auth]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/loco-new/base_template/src/controllers/auth.rs
[wizard]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/loco-new/src/wizard.rs
[settings]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/loco-new/src/settings.rs
[docker]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/loco-gen/src/templates/deployment/docker/docker.t
[dbcfg]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/config/database.rs
[connect]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/db/connect.rs
[queuecfg]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/config/queue.rs
[authcfg]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/config/auth.rs
[storcfg]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/config/storage.rs
[pg]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/bgworker/pg.rs
[redisq]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/bgworker/redis.rs
[worker]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/bgworker/mod.rs
[redissess]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/auth/session_store/redis.rs
[rediscache]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/cache/drivers/redis.rs
[hash]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/hash.rs
[jwtsrc]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/auth/jwt.rs
[aws]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/storage/drivers/aws.rs
[tenancy]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/how-to/multi-tenancy.md
[validate]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/how-to/validate-requests.md
[jwt]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/how-to/jwt-auth.md
[apikey]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/how-to/api-key-auth.md
[queue]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/how-to/choose-queue-backend.md
[sched]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/how-to/schedule-jobs.md
[storage]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/how-to/configure-storage.md
[cache]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/how-to/use-cache.md
[logdoc]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/how-to/configure-logging.md
[deploy]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/how-to/deploy.md
