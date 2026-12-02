# What Laravel Rust's beta provides against our application

Research for [#2](https://github.com/TLB-Labs/web-benchmark/issues/2). Checked 2026-12-02, about 12:15 UTC. Based on reading documentation, source and crate contents; nothing was installed, compiled or run. Feature claims come from documentation at [`3693a2d`](https://github.com/laravel/rust-framework/commit/3693a2dc291f2c0508ca3209cac50f0087fa7f05) (branch `0.x`), whose only documentation difference from 0.1.4 is SQLite URL options in `database.md`.

## Summary

- **Every technical area in the ticket has first-party support**: PostgreSQL, ORM, migrations, validation, session authentication, bcrypt, policies, queues, scheduler, S3-compatible storage, Redis, transactions and row locks, logging, deployment. No area needs replacing with a separate library.
- **What is missing or partial for our application**: API tokens need a hand-written guard; soft deletes and global scopes do not exist; there is no database (in-app) notification channel, no SMTP, no Argon2id, no role/permission tables, no activity log, and no migration rollback. Most are small application code. Spatie publishes ports for [roles and permissions](https://crates.io/crates/spatie-laravel-permission) and [activity log](https://crates.io/crates/spatie-laravel-activitylog).
- **Pin 0.1.4** (crates.io, 2026-12-01 21:48 UTC), Rust 1.99 or later, MIT.
- **The upgrade contract is written down**: before 1.0, minor versions may break, patch versions promise not to. "Stable" is planned "after about six to eight weeks of feedback", with no date.
- **Main benchmark risks**: a pool of 10 connections by default, single-job queue workers by default, no documented HTTP thread setting, per-request tracing cost that open pull requests aim to remove, and fast change (103 open pull requests one day after launch).

## Version, commit, Rust and licence

There are two repositories: [laravel/rust](https://github.com/laravel/rust) is only the application skeleton. The framework is [laravel/rust-framework](https://github.com/laravel/rust-framework), published as crate `laravel-rust`.

| Item | Value | Source |
| --- | --- | --- |
| Newest framework release | `laravel-rust` 0.1.4, 2026-12-01 21:48 UTC | [crates.io API](https://crates.io/api/v1/crates/laravel-rust) |
| Earlier releases | 0.1.0 (2026-11-29), 0.1.1 (2026-11-30), 0.1.2 and 0.1.3 (2026-12-01) | [crates.io API](https://crates.io/api/v1/crates/laravel-rust) |
| Framework commit for 0.1.4 | **Not publicly tagged.** Git tags stop at [v0.1.3](https://github.com/laravel/rust-framework/tags). The crate records commit `1bd3cdf1129c093b0c19042d5a5ebd4f16b4a610`, which GitHub does not have | [crate file](https://static.crates.io/crates/laravel-rust/laravel-rust-0.1.4.crate), `.cargo_vcs_info.json` |
| Closest public commit | [`a1b542b`](https://github.com/laravel/rust-framework/commit/a1b542bf6e3f31064646c273703040922f805aca): the facade, database, queue and HTTP crates' `src` are identical to 0.1.4. The other internal crates were not compared | Own comparison |
| Head of `0.x` (a `dev` entry) | [`3693a2d`](https://github.com/laravel/rust-framework/commit/3693a2dc291f2c0508ca3209cac50f0087fa7f05), 2026-12-01 22:21 UTC | Git log |
| Skeleton | [v0.1.2](https://github.com/laravel/rust/releases/tag/v0.1.2) (`d72b9ce`); head [`af5a71e`](https://github.com/laravel/rust/commit/af5a71e6cc376e17101377af2498388d3012c1b6). No committed `Cargo.lock` | Repository |
| Minimum Rust | 1.99, edition 2024. Rust 1.99.0 is dated Oct 1 and the newest stable is 1.100.1 (2026-11-27 channel) | [Cargo.toml](https://github.com/laravel/rust/blob/d72b9cec3a1ee5917950983e35148fff3f471321/Cargo.toml), [Rust releases](https://blog.rust-lang.org/releases/), [channel file](https://static.rust-lang.org/dist/channel-rust-stable.toml) |
| Licence | MIT, © Laravel Holdings Inc. | [LICENSE.md](https://github.com/laravel/rust-framework/blob/3693a2dc291f2c0508ca3209cac50f0087fa7f05/LICENSE.md) |
| Locked dependencies in the 0.1.4 crate | axum 0.8.9, tokio 1.53.2, sqlx 0.9.0, redis 1.7.1, bcrypt 0.19.3, hyper 1.11.1 | [crate file](https://static.crates.io/crates/laravel-rust/laravel-rust-0.1.4.crate), `Cargo.lock` |

Both repositories' GitHub releases and the crate versions carry no pre-release marker. "Beta" comes from the [installation guide](https://laravel.com/rust/docs/installation) and the [launch post](https://laravel.com/blog/introducing-laravel-for-rust), so our `beta` channel label has to be set by us. Because the skeleton requires `laravel-rust = "0.1"` and has no lock file, we must commit our own `Cargo.lock`.

## Capability table

"First-party" means documented and in the framework. Versions of gap fillers are the newest on crates.io today.

| Area | Status | What it provides | Gap and filler |
| --- | --- | --- | --- |
| PostgreSQL | First-party | SQLx driver behind feature `database-postgres`, default in new apps; read replicas, several connections, native SQLx access ([database](https://laravel.com/rust/docs/database)) | No minimum PostgreSQL version found |
| ORM | Partly | Compile-time column names; has-one/many, belongs-to, many-to-many with join-row columns, polymorphic; explicit eager loading; counts and aggregates; UUIDv7/ULID keys; hooks and events ([models](https://laravel.com/rust/docs/models), [relationships](https://laravel.com/rust/docs/model-relationships)) | No soft deletes ([PR #387](https://github.com/laravel/rust-framework/pull/387), [#399](https://github.com/laravel/rust-framework/pull/399) open; `soft_deletes()` in the schema builder only adds the column), no global scopes ([#451](https://github.com/laravel/rust-framework/issues/451)), no composite primary keys ([#499](https://github.com/laravel/rust-framework/issues/499)). Use explicit `filter` scopes in application code |
| Migrations | First-party | Rust files compiled into the binary; transactional on PostgreSQL; concurrent index builds ([migrations](https://laravel.com/rust/docs/migrations)) | Forward-only, no rollback; `migrate` takes no lock, so run it once per deploy (both same page). Filler not needed |
| Validation | First-party | Typed structs; rules for text, numbers, dates, files, nested objects, lists, `unique`/`exists`, async custom rules; 422 JSON errors; mandatory authorisation declaration ([validation](https://laravel.com/rust/docs/validation)) | None found for our areas |
| Authentication | Partly | Session guard, remember-me, password reset, email verification, OAuth, plus `RequestGuard` for bearer tokens ([authentication](https://laravel.com/rust/docs/authentication)) | No token issue/storage (Sanctum equivalent): write a guard, as the docs show, using `sha2`. A guard that returns no user always gives 401; no session fallback ([#463](https://github.com/laravel/rust-framework/issues/463)). One session guard per app. No two-factor or password confirmation ([#505](https://github.com/laravel/rust-framework/issues/505)) |
| Password hashing | First-party, bcrypt only | Cost 12 by default, `BCRYPT_ROUNDS`, 72-byte limit enforced, automatic rehash ([hashing](https://laravel.com/rust/docs/hashing)); runs on Tokio's blocking pool ([source](https://github.com/laravel/rust-framework/blob/3693a2dc291f2c0508ca3209cac50f0087fa7f05/crates/core/src/hash/mod.rs#L67)) | No Argon2id ([#452](https://github.com/laravel/rust-framework/issues/452), [PR #494](https://github.com/laravel/rust-framework/pull/494) open). Filler: [`argon2`](https://crates.io/crates/argon2) 0.6.0 |
| Authorisation policies | First-party | `#[policy]` structs, async checks, `before`, denial as 404 ([authorization](https://laravel.com/rust/docs/authorization)) | No role or permission storage; fill with application tables, or `spatie-laravel-permission` 0.1.1 |
| Background jobs | First-party | Database, Redis, SQS and Cloud drivers; retries, backoff, timeouts, chains, batches, after-commit dispatch, failed-job table; also durable workflows ([queues](https://laravel.com/rust/docs/queues), [workflows](https://laravel.com/rust/docs/workflows)) | No Redis key prefix, so separate apps need separate Redis servers (queues page); models in jobs are read on the worker's default connection ([#413](https://github.com/laravel/rust-framework/issues/413)) |
| Scheduler | First-party | `schedule:run` from cron, overlap locks, single-runner, sub-minute ([scheduling](https://laravel.com/rust/docs/scheduling)) | UTC only (same page). December last-day schedules are skipped with cronexpr 1.7.0; fixed upstream in 1.7.1 ([PR #473](https://github.com/laravel/rust-framework/pull/473)) |
| S3-compatible storage | First-party | Feature `s3` (not enabled in the skeleton); custom endpoint and path style; presigned download and upload URLs; streaming ([filesystem](https://laravel.com/rust/docs/filesystem)) | No custom drivers ([#385](https://github.com/laravel/rust-framework/issues/385)). The guide names MinIO as supported |
| Redis | First-party | Feature `redis`: cache, sessions, queues, rate limits, pipelines, scripts, pub/sub, clusters; Valkey compatible ([redis](https://laravel.com/rust/docs/redis)) | Clones share one multiplexed connection ([source](https://github.com/laravel/rust-framework/blob/3693a2dc291f2c0508ca3209cac50f0087fa7f05/crates/redis/src/redis/connection.rs#L25)) |
| Transactions | First-party | Closure and manual transactions, savepoints, after-commit hooks, deadlock retry ([database](https://laravel.com/rust/docs/database#transactions)) | No isolation-level setting found in the docs or database crate; use raw SQL |
| Locking | First-party | `lock_for_update`, `shared_lock`, `skip_locked`, `no_wait` ([queries](https://laravel.com/rust/docs/queries#pessimistic-locking)); cache locks ([cache](https://laravel.com/rust/docs/cache#atomic-locks)) | No built-in optimistic locking found; a version column with a conditional update covers it |
| Logging | First-party | `tracing`; text or JSON; request IDs; stderr, stdout or daily files ([logging](https://laravel.com/rust/docs/logging)). OpenTelemetry traces ([tracing](https://laravel.com/rust/docs/tracing)) | No metrics export documented on the tracing page |

### Application areas

- **Organisations, memberships, roles and permissions**: many-to-many relationships with typed join rows plus policies. Single-database tenancy has no global scope, so every query needs an explicit tenant filter; [#451](https://github.com/laravel/rust-framework/issues/451) notes `Project::find(id)` returns another tenant's row. [PR #514](https://github.com/laravel/rust-framework/pull/514) proposes route scoping. Policies can hide other tenants' records as 404.
- **Users, customers, projects, work orders, tasks, comments**: models, pagination (offset, simple and [cursor](https://laravel.com/rust/docs/pagination)), search through the first-party `search` feature ([docs](https://laravel.com/rust/docs/search)).
- **Attachments**: validated multipart uploads that stream to disk. Defaults are 16 MB per multipart form, 2 MB for other bodies and 20 files ([middleware](https://laravel.com/rust/docs/middleware#body-size)).
- **Activity logs**: no first-party feature. Model events expose old and new values, but bulk updates skip them ([models](https://laravel.com/rust/docs/models#which-writes-run-hooks-and-events)). Filler: `spatie-laravel-activitylog` 0.2.0.
- **Notifications**: email, SMS, Slack or a package channel; no database channel ([notifications](https://laravel.com/rust/docs/notifications)), so in-app notifications are an application table. Email transports are Resend, SES and log; no SMTP, and an SMTP pull request was closed with "we not doing this" ([#196](https://github.com/laravel/rust-framework/pull/196), [mail](https://laravel.com/rust/docs/mail)). For SMTP use [`lettre`](https://crates.io/crates/lettre) 0.11.24 through a custom transport.

The Spatie crates were not evaluated beyond their crates.io entries (both 2026-12-01, minimum Rust 1.99).

## Production deployment and worker tuning

- **One release binary** plus `public/`, `resources/views/` and `storage/`. Run it with no arguments; it listens on 127.0.0.1:8000; SIGTERM drains for 20 seconds ([deployment](https://laravel.com/rust/docs/deployment)). No Dockerfile guidance was found.
- **No release profile tuning in the skeleton**: its `Cargo.toml` sets only dev profiles, so LTO and codegen units are Cargo defaults. It does set mimalloc as allocator ([main.rs](https://github.com/laravel/rust/blob/d72b9cec3a1ee5917950983e35148fff3f471321/src/main.rs)).
- **HTTP threads**: one multi-threaded process. The framework calls `tokio::runtime::Runtime::new()` ([source](https://github.com/laravel/rust-framework/blob/3693a2dc291f2c0508ca3209cac50f0087fa7f05/src/foundation/console.rs#L76)) with no setting of its own. Tokio then uses `TOKIO_WORKER_THREADS` or the available parallelism ([Tokio source](https://docs.rs/tokio/1.53.2/src/tokio/loom/std/mod.rs.html)). Under our CPU cap this should follow affinity, but that is inference: measure it.
- **Database pool**: 10 connections per process by default, `DB_MAX_CONNECTIONS` to change, 30-second acquire timeout ([database](https://laravel.com/rust/docs/database)). Likely the first thing to tune, with equal budgets across entries.
- **Connection limit**: `SERVER_MAX_CONNECTIONS`, default 8,192, 0 disables ([deployment](https://laravel.com/rust/docs/deployment#limiting-connections)).
- **Queue workers**: `queue:work --concurrency` defaults to 1, idle polling sleeps 3 seconds, and the Redis `block_for` setting avoids that polling delay ([queues](https://laravel.com/rust/docs/queues)). Set both explicitly for queue-latency tests. Restart on every deploy.
- **Drivers**: the skeleton's [`.env.example`](https://github.com/laravel/rust/blob/d72b9cec3a1ee5917950983e35148fff3f471321/.env.example) uses the database for sessions, cache and queue. Moving these to Redis is an explicit choice.

## Known issues

Open on 2026-12-02: 32 issues and 103 pull requests in rust-framework (GitHub counts, from listing). No published GitHub security advisories. Those most relevant to us:

| Issue | Effect on us |
| --- | --- |
| [PR #443](https://github.com/laravel/rust-framework/pull/443), [#430](https://github.com/laravel/rust-framework/pull/430) (open) | Report that every request pays for tracing spans even when unused; a merge would change our results |
| [PR #437](https://github.com/laravel/rust-framework/pull/437), [#441](https://github.com/laravel/rust-framework/pull/441) (open) | Report no header, idle or body read timeouts on HTTP connections; put a proxy in front |
| [#461](https://github.com/laravel/rust-framework/issues/461) | `serde_json` `arbitrary_precision` is forced on for the whole build and can break other crates' JSON parsing |
| [#479](https://github.com/laravel/rust-framework/issues/479) | Mixed `name[]` and `name[key]` fields lose values |
| [#420](https://github.com/laravel/rust-framework/issues/420) | PostgreSQL enum check constraints can survive a column change |
| [PR #488](https://github.com/laravel/rust-framework/pull/488) (open) | Clearing the cache can restart queue workers |
| [#442](https://github.com/laravel/rust-framework/issues/442) | Wrong rows after mixed binding types. MySQL only, so not us |
| [#495](https://github.com/laravel/rust-framework/issues/495) | `workflow:retry` can rerun a handled step; only if we use workflows |

## Release plan to 1.0

- "we plan to call it stable after about six to eight weeks of feedback" ([Laravel, 2026-12-01](https://laravel.com/blog/laravel-rust-and-laravel-cloud-for-every-framework)). That works out to roughly 12 to 26 January 2027 (our arithmetic; Laravel gives no date).
- Remaining gaps against Laravel PHP "will be closed within the coming weeks", unlisted ([launch post](https://laravel.com/blog/introducing-laravel-for-rust)).
- Until 1.0 a minor release such as 0.2 may break APIs; patch releases "never require changes to your application" ([UPGRADE.md](https://github.com/laravel/rust-framework/blob/3693a2dc291f2c0508ca3209cac50f0087fa7f05/UPGRADE.md)).
- No support or security-lifetime policy for 1.x, and no minimum-Rust policy, as raised in [#502](https://github.com/laravel/rust-framework/issues/502) (open, unanswered).
- No milestones or public roadmap were found in the repository.

## Laravel's own performance claim

The "18x" figure is Laravel's read-only test of two endpoints over 200 posts and 10 authors, on Laravel Cloud with MySQL: best 10-second window without failures, 1,774 against 97 requests per second. Rocket reached 1,623 and Beego 1,596 in the same test, so most of the gap is compiled-versus-PHP rather than framework-specific ([post](https://laravel.com/blog/laravel-rust-benchmark), [code](https://github.com/laravel/laravel-framework-benchmarking-2026)). At 50 requests per second the p50 was 62 ms against 78 ms. Median cold Cloud build was 3m 1s for Laravel Rust and 27s for Laravel PHP. The PHP runtime mode is not named in the post text we read, and the benchmark code was not read.

Laravel Rust is [built on Axum and Tokio](https://laravel.com/blog/introducing-laravel-for-rust), so our Axum entry is also its closest reference point.

## Could not verify

- The exact public commit of 0.1.4.
- That any documented feature works; nothing was run.
- Minimum PostgreSQL version, and which Rust version Laravel uses for its own release builds.
- Claims in open issues and pull requests are their authors' reports; maintainers may not have confirmed them.
