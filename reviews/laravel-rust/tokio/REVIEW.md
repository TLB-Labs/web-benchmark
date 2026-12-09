# Review: laravel-rust/tokio

- **Kind:** Independent agent review (cited sources). The reviewer wrote neither the implementation nor its tuning.
- **Reviewer:** Claude Opus 5.5 (`claude-opus-5-5`)
- **Date:** 2026-12-09
- **Entry revision:** main `d1f3dfd2601f8f995df8282a0a31c08c3bb23ed7`. Small qualification ran at `6c3b4be`. `d1f3dfd` changed only `compliance/`, which the reviewed-input digest excludes.
- **Profile and rules:** `idiomatic-production`, rules revision `1`, allocations `baseline`, `core-scaling` and `memory-scaling`.
- **Verdict:** changes requested, on [#212](https://github.com/TLB-Labs/web-benchmark/issues/212), [#216](https://github.com/TLB-Labs/web-benchmark/issues/216) and [#217](https://github.com/TLB-Labs/web-benchmark/issues/217). Nothing is blocking. The pins, the process model, auth, tenant isolation and the job guarantees all hold against the released 0.1.4 crates.

## Scope digests

These are the reviewed-input digests from the retained qualifying Small passes. Each one recomputes from its qualification record. Every source, lock, schema and platform-rule file in those records matches `d1f3dfd`, and each `resolvedManifest` equals the current manifest without `review`.

| Allocation | `reviewedInputSha256` (qualification at `6c3b4be`) |
|---|---|
| baseline | `ad0f3155983f1f49ef4ec4418e73d6bb4ad5a0586d32d1bb7ab1a5c930a11a2f` |
| core-scaling | `a1034b5ac058330c2e5eabb01c941355395fc657c169c4a5d77f03978b7c2add` |
| memory-scaling | `5d25fcecf297d246a44386709d35f8788991b7632be4671234c374ec3922beb7` |

`review.scope` is left out of the manifest on purpose. The manifest lists its own `entry.yaml` under `sourceFiles`, so these digests change as soon as the review block is edited (#207). The build key and the frozen receipts are unaffected.

## What was checked

Upstream code was read from the published `laravel-rust-*` 0.1.4 crates. Their `.cargo_vcs_info.json` records commit `1bd3cdf1129c093b0c19042d5a5ebd4f16b4a610`. The GitHub repository has tags v0.1.3, v0.1.5 and v0.1.6 but none for 0.1.4, as SOURCE.md says.

- **Pins and channel.**
  - The `laravel-rust` 0.1.4 crate's SHA-256 is `720eb3a3…1bca`. It matches `framework.pin`, Cargo.lock and crates.io (published 2026-12-01, not yanked).
  - These match their `runtime.components` checksums: tokio 1.54.1, sqlx 0.9.1, mimalloc 0.1.52 and aws-sdk-s3 1.154.0.
  - Features are `database-postgres` and `s3`, with default features off.
  - The channel is `beta`, citing the launch post, which matches #31.
  - mimalloc is the global allocator, as in the [starter's `main.rs`](https://github.com/laravel/rust/blob/d72b9cec3a1ee5917950983e35148fff3f471321/src/main.rs).
  - The builder is `rust:1.100.1-slim-trixie` and the runtime is `distroless/cc-debian13`, both by digest. The image runs as UID 65532.
  - The build uses the stock release profile with no PGO, and checks crate SHA-256 before vendoring.
- **Process model and settings.**
  - Processes: one `serve` web process and one worker, `queue:work database --concurrency=1 --sleep=1`, which matches the Laravel Rust row in #31.
  - Lease is 60 s with a 15 s heartbeat (laravel-rust-queue-0.1.4 `src/queue/driver.rs:16,20`).
  - Claiming increments `attempts` atomically (`src/queue/database.rs:161-188`), and a reservation over the tries limit fails before `handle` (`src/queue/worker.rs:413-426`). Every job uses 3 tries, 2 s backoff and a 125 s timeout.
  - TCP_NODELAY is set on every accepted connection (laravel-rust-0.1.4 `src/foundation/connections.rs:43`).
  - Connections total 24: web 20, worker 3 and inspection 1.
  - Logs are JSON at info. Laravel Rust drops access lines outside local development (`src/foundation/kernel.rs:121`), so nginx's access log is the only one.
- **Auth and isolation.**
  - Tokens are 32 bytes from `getrandom`, encoded as unpadded base64url. Only the SHA-256 hex digest is stored. Expiry is 24 h, lookup does no write, and logout deletes the token by user and digest.
  - The guard rejects a repeated Authorization header and wrong-length tokens (`src/auth.rs:33-100`).
  - Laravel Rust's bcrypt runs make, check and its equal-work path in `spawn_blocking` (laravel-rust-core-0.1.4 `src/hash/mod.rs:67,99,149`) at cost 12 and emits `$2y$`.
  - Each organisation route re-reads membership and grants inside the request transaction, with no cache. Model queries are scoped by organisation, recipient or requester.
- **Jobs.**
  - Dispatch uses Laravel Rust's `after_commit` (laravel-rust-queue-0.1.4 `src/queue/dispatch.rs:171`), so a rolled-back command enqueues nothing.
  - Terminal-failure gap filler: an `AFTER DELETE` trigger records `failed_jobs` when `attempts >= 3 AND NOT effect_committed`. Each success path sets `effect_committed` in the effect's own transaction, guarded on the attempt number, so a stale attempt rolls back. Three failed starts, or a fourth reservation after kills, therefore leave a durable failure.
  - A one-second tick then publishes `generation_failed` and the terminal notification atomically.
  - A healthy long attempt keeps its lease through heartbeats, so the 60 s lease only takes effect after a kill. Recovery then takes about 63 s, inside the 180 s limit.
  - The 120 s deadline is enforced on a monotonic clock and by `transaction_timeout`. Publication requires the current attempt and `finished_at IS NULL` under the row lock.
  - The compliance cases for late-healthy (about 118 s) and three-killed-starts passed in Small qualification.
- **Files.**
  - Uploads use `write_stream` from a seekable spool: a known-length PUT, or 8 MiB multipart above that. Checksums keep the SDK defaults and addressing is path-style (laravel-rust-http-0.1.4 `src/storage/s3.rs:206-330`).
  - Downloads stream after a length check. `DeleteObject` treats a missing object as success.
- **Tuning.**
  - Receipts match the retained sweeps (`sweepId` and `sweepSha256`), and the values are registered candidates:
    - baseline: `{tokio-threads 12, db-pool 10}`, selected on a 0.2 % CPU tie-break at 2500;
    - core-scaling: `{2, 6}` at 4000;
    - memory-scaling: `{6, 18}` at 4000.
  - Six configurations per allocation.
  - Every finalist was database-limited and/or generator-limited (see finding 2).

## Findings

1. **should-fix, needs a cross-entry ruling: [#212](https://github.com/TLB-Labs/web-benchmark/issues/212).** Every write takes `FOR UPDATE` on the organisation row (`src/work.rs:97`), which serialises writes per tenant and makes foreign-key checks wait behind them. This is disclosed and is the same design as Axum and Loco.
2. **should-fix, evidence: [#216](https://github.com/TLB-Labs/web-benchmark/issues/216).** `SOURCE.md:3` still says "Review and tuning are pending". It leaves out:
   - The external limit that hid capacity differences during tuning, which #31 requires: baseline confirmed only 2500, while 2 cores confirmed 4000.
   - That Laravel Rust's offloaded bcrypt runs on Tokio's default blocking pool, which allows up to 512 threads (`Runtime::new()`, laravel-rust-0.1.4 `src/foundation/console.rs:75`), whereas Axum and Loco allow one bcrypt at a time per physical core.
   - That with worker concurrency 1, a long report attempt delays notification and deletion jobs behind it.
   - That 0.1.5 and 0.1.6 add request-path hardening that 0.1.4 lacks ([#619](https://github.com/laravel/rust-framework/pull/619), [#616](https://github.com/laravel/rust-framework/pull/616), [#638](https://github.com/laravel/rust-framework/pull/638), [#394](https://github.com/laravel/rust-framework/pull/394)). nginx request buffering and the entry's raw JSON reader mitigate the request-path cases. A re-pin is the owner's decision.
3. **should-fix, contract: [#217](https://github.com/TLB-Labs/web-benchmark/issues/217).** `/_bench/ready` probes only PostgreSQL (`src/lib.rs:86-93`), although the web process uses S3, and the worker already probes it (`src/jobs.rs:47`). The same issue proposes dropping the redundant `rustls` dependency and provider install (`src/main.rs:7-9`). Laravel Rust 0.1.4 already installs the provider (laravel-rust-core-0.1.4 `src/tls.rs:3-8`), and the starter has no such call. Ship both with the next code change.

## Known limitations (to show with results)

- Beta channel. The 0.1.4 crate has no public tag, so the crate archive is the source of truth (disclosed).
- Enqueue happens after commit, so a crash between commit and enqueue can lose a job, and a lost report enqueue leaves the report `queued` (disclosed).
- The terminal-failure gap filler depends on the 0.1.4 queue envelope, the reservation predicate and the tries limit. It must be re-reviewed on any re-pin (disclosed).
- The worker runs at concurrency 1 with no worker-stage candidates, because the stock command takes concurrency only from argv (head-of-line effect: #216).
- bcrypt concurrency is unbounded (#216).
- The JSON reader takes raw bytes with a 16 MiB cap, so nginx's 10,065,536-byte envelope is the effective limit.
- Writes are serialised per organisation by the organisation row lock (#212).
- A failed command or attempt can leave unused S3 objects, with no automated cleanup (disclosed).
- No login throttling, invitation email or email ownership verification (disclosed).
