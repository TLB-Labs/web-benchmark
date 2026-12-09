# Review: loco/tokio

- **Kind:** Independent agent review (cited sources). The reviewer wrote neither the implementation nor its tuning.
- **Reviewer:** Claude Opus 5.5 (`claude-opus-5-5`)
- **Date:** 2026-12-09
- **Entry revision:** main `d1f3dfd2601f8f995df8282a0a31c08c3bb23ed7`. Small qualification ran at `6c3b4be`. `d1f3dfd` changed only `compliance/`, which the reviewed-input digest excludes.
- **Profile and rules:** `idiomatic-production`, rules revision `1`, allocations `baseline`, `core-scaling` and `memory-scaling`.
- **Verdict:** changes requested, on [#212](https://github.com/TLB-Labs/web-benchmark/issues/212), [#215](https://github.com/TLB-Labs/web-benchmark/issues/215) and [#217](https://github.com/TLB-Labs/web-benchmark/issues/217). Nothing is blocking. Pins, deployment, correctness, security and the job guarantees all hold against released Loco 1.4.0 and SeaORM 2.0.4.

## Scope digests

These are the reviewed-input digests from the retained qualifying Small passes. Each one recomputes from its qualification record. Every source, lock, schema and platform-rule file in those records matches `d1f3dfd`, and each `resolvedManifest` equals the current manifest without `review`.

| Allocation | `reviewedInputSha256` (qualification at `6c3b4be`) |
|---|---|
| baseline | `8b86efe8a86e4170701677788edb41ce7b608b9e7f01c42b9060bdca70095fbf` |
| core-scaling | `247d870ac0f7b5621430d02cd32617d824ede2ee4beeaf073ef40bf02043b2ee` |
| memory-scaling | `40e2edd275a559d9c610d3a1b0e0e153f5e4b259b6f476f58802dd083ebb2dd1` |

`review.scope` is left out of the manifest on purpose. The manifest lists its own `entry.yaml` under `sourceFiles`, so these digests change once the review block is edited (#207). The build key and frozen receipts are unaffected.

## What was checked

Upstream code was read from the published crates: loco-rs 1.4.0 (`e3e843a8…`, matching crates.io and `entry.yaml`), sea-orm 2.0.4, and opendal-core and opendal-service-s3 0.58.2. Template files were read at the crate's VCS commit [`34fe822`](https://github.com/loco-rs/loco/tree/34fe822243e8dff5420ac1afdde893e165e99b64).

- **Pins and locks.** These match the fixed Loco row in #31: loco-rs `=1.4.0` (published crate and checksum), axum 0.8.9, sea-orm and sea-orm-migration 2.0.4, sqlx 0.9.1, tokio 1.54.1 and opendal 0.58.2. bcrypt `=0.19.2` is shared with Axum. validator 0.20.0 is Loco's own line; the 0.21.0 pin in #31 belongs to the Axum row. The artifact lock lists exactly the 487 registry crates in Cargo.lock with the same checksums, and Cargo.lock has no git or path sources.
- **Build and image.**
  - Builder `rust:1.100.1-slim-trixie` and runtime `distroless/cc-debian13`, both by digest, so builder and runtime are both Debian 13. The runtime runs as UID 65532.
  - Plain `cargo build --release --locked --offline` with no profile override: stock LTO, no PGO. The allocator is the system one, as in the starter's `loco-new/base_template/Cargo.toml.t`, which sets none.
- **Boot and hooks** (`src/app.rs`, `src/main.rs`).
  - Only `LOCO_ENV=production` is accepted.
  - Startup uses `boot::create_context` plus `boot::run_app`, not `create_app`, because `create_app` runs `db::converge` and `bgworker::converge`, which apply queue DDL (loco-rs 1.4.0 `src/boot.rs:465-487`). The spec forbids runtime DDL, so this departure is justified.
  - Bookkeeping runs the Loco migrator plus `queue.setup()` with preparation credentials.
  - The `serve` hook sets TCP_NODELAY through Axum's [`ListenerExt::tap_io`](https://docs.rs/axum/0.8.9/axum/serve/trait.ListenerExt.html) and shuts down gracefully on `boot::shutdown_signal`.
- **Settings** (`config/production.yaml`).
  - JSON logs at info; SQL logging off.
  - Compression and ETag are off. Loco's ETag middleware buffers the body, which the spec forbids.
  - `limit_payload` is 10,065,536, the same as nginx.
  - `auto_migrate`, truncate and recreate are all false.
  - Pools are explicit: web business 12 (frozen), web queue 2, worker business 2, worker queue 4 and inspection 1. That is 21 connections at the frozen size and 24 at the largest candidate, within the cap of 24.
  - SQLx acquire pings stay on: SeaORM 2.0.4 defaults `test_before_acquire: true` (`src/database/mod.rs:279`).
- **Queue.** These settings match the Loco row in #31:
  - 1 s polling and `max_retries() = 2` on every worker; Loco's default is 0 (`src/bgworker/mod.rs:920`).
  - The reaper requeues jobs older than one minute and sweeps every 5 s (`src/bgworker/pg.rs:835-858`).
  - A killed job therefore returns in about 65 s, inside the 180 s limit.
  - The worker writes its ready marker atomically, then runs the queue. SIGTERM cancels the queue token, and in-flight handlers are awaited (`pg.rs:151-193`).
- **Auth and isolation.**
  - Tokens and digests follow the spec: 32 `getrandom` bytes in unpadded base64url, SHA-256 hex digest, 24 h expiry, no last-used write, and logout deletes the token.
  - The bearer parser rejects a duplicate header or a token that is not exactly 43 characters.
  - An unknown email runs bcrypt against a dummy hash. bcrypt cost 12 runs in `spawn_blocking` with one permit per physical core, using the same method as Axum.
  - The organisation comes from the path only, and membership and grants are read per request with no cache. Reports require the requester and `see_reports`, otherwise they return 404.
- **Jobs.**
  - Enqueue happens after `tx.commit()` at every call site, so a rolled-back command enqueues nothing. The crash gap is disclosed.
  - `loco_job_attempts` is an atomic `INSERT … ON CONFLICT … WHERE starts < 3 RETURNING` with CHECK 1..3. Reports guard on `attempt_number` under `FOR UPDATE`.
  - Loco's own retry count includes only returned errors (`sql.rs`, `pg.rs:53-61`), so the application guard is what limits hard kills, as SOURCE.md says.
  - The 120 s limit is enforced by both `timeout_at` and `transaction_timeout`. Publication requires `state = running` and the attempt's own `attempt_number`.
  - Exhaustion publishes `failed/generation_failed` and the terminal notification in one transaction. Notification batches use `ON CONFLICT DO NOTHING`.
- **Files.**
  - Upload uses Axum's `Multipart`, spools to a tempfile and returns 413 above 10,000,000 bytes. It accepts one file part, checks signatures, and stores the object before metadata, rechecking under the lock.
  - Loco's `upload_stream` takes no write options, so the entry calls `writer_with().content_type()` on the same operator.
  - Download sends an ASCII fallback and an RFC 5987 filename.
  - Deletion goes through `ctx.storage`, which retries using OpenDAL's `RetryLayer` (`src/storage/drivers/opendal_adapter.rs:20-25`).
- **Tuning.**
  - All three receipts froze the registered baseline: `tokio-threads` 6, 2 and 6, `db-pool` 12, one queue worker. Each sweep used 7 of the allowed 12 configurations.
  - The retained `sweep.json` digests equal the receipts' `sweepSha256`.
  - Every confirmed finalist was database-limited at a common rate (4000, 2437 and 2109), and the 5 % tie-breaks kept the baseline (`platform/src/wb/tuning/protocol.py:106-129`).

## Findings

1. **should-fix, needs a cross-entry ruling: [#212](https://github.com/TLB-Labs/web-benchmark/issues/212).** Every write command takes `FOR UPDATE` on the organisation row (`src/controllers/mod.rs:29-45`, `src/repository.rs:36`). This is the same design and the same consequences as Axum: per-tenant write serialisation, and foreign-key checks waiting behind it. It is disclosed.
2. **should-fix, evidence: [#215](https://github.com/TLB-Labs/web-benchmark/issues/215).** SOURCE.md is missing disclosures the spec requires:
   - no login throttling, invitation email or email ownership verification;
   - the database limit that hid capacity differences during tuning;
   - the "stronger guarantee" that would close the commit-to-enqueue gap. Loco's `enqueue` uses its own pool, so a transactional outbox would be needed.

   `SOURCE.md:55` still says "Review and tuning are pending".
3. **should-fix, idiom: [#215](https://github.com/TLB-Labs/web-benchmark/issues/215).**
   - Loco's default `logger` and `request_id` middleware are disabled in favour of a custom span (`config/production.yaml:15-16`, `src/problem.rs:303-316`). SOURCE.md:21 says this removes "Loco access logging".
   - That reason is wrong. Loco's logger is a `TraceLayer` with only a custom `make_span_with` (loco-rs 1.4.0 `src/controller/middleware/logger.rs:69-98`). Its default request and response events are DEBUG ([tower-http `DefaultOnResponse`](https://docs.rs/tower-http/0.6.11/tower_http/trace/struct.DefaultOnResponse.html)), so at `info` it writes no access record.
   - Correction: re-enable the defaults, or document the real reason.
4. **should-fix, contract: [#217](https://github.com/TLB-Labs/web-benchmark/issues/217).** `/_bench/ready` pings only the business and queue pools (`src/app.rs:214-224`), but the web process depends on S3. Low priority: scored runs start S3 first.

## Known limitations (to show with results)

These are disclosed in SOURCE.md unless the entry says otherwise.

- Commit-to-enqueue crash gap: a lost enqueue can leave a report queued, drop a notification batch or leave an object unreclaimed.
- Leases are heartbeat-based with no per-reservation token. A live worker cut off from heartbeats for 60 s can overlap with a redelivery. Report fencing and conflict-safe notification writes contain the effect.
- An exhausted delivery can use up Loco's remaining native retries as no-op runs before the queue row is marked failed.
- Finished `pg_loco_queue` and `loco_job_attempts` rows are kept without retention. Loco 1.4.0 offers an opt-in `queue.retention` that is not used; SOURCE.md does not mention it (#215).
- An S3 object can be left unused after a failed metadata commit or an abandoned report attempt, and cleanup is manual.
- Writes are serialised per organisation by the organisation row lock (#212).
- Retry backoff is 2 s, doubling, instead of Loco's 5 s default. This is within the spec, which fixes no Loco backoff.
