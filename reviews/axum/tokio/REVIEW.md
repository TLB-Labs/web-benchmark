# Review: axum/tokio

- **Kind:** Independent agent review (cited sources). The reviewer wrote neither the implementation nor its tuning.
- **Reviewer:** Claude Opus 5.5 (`claude-opus-5-5`)
- **Date:** 2026-12-09
- **Entry revision:** main `d1f3dfd2601f8f995df8282a0a31c08c3bb23ed7`. Small qualification ran at `6c3b4be`. `d1f3dfd` changed only `compliance/`, which the reviewed-input digest excludes.
- **Profile and rules:** `idiomatic-production`, rules revision `1`, allocations `baseline`, `core-scaling` and `memory-scaling`.
- **Verdict:** changes requested, on [#212](https://github.com/TLB-Labs/web-benchmark/issues/212), [#213](https://github.com/TLB-Labs/web-benchmark/issues/213) and [#214](https://github.com/TLB-Labs/web-benchmark/issues/214). Nothing is blocking: correctness, security, tenant isolation and the job guarantees all hold.

## Scope digests

These are the reviewed-input digests from the retained qualifying Small passes. Each one recomputes from its qualification record. Every source, lock, schema and platform-rule file in those records matches `d1f3dfd`, and each `resolvedManifest` equals the current manifest without `review`.

| Allocation | `reviewedInputSha256` (qualification at `6c3b4be`) |
|---|---|
| baseline | `31f5b9f69fcae4dbdcc14ed5cea42fb13d39286fbb2bbd902fab5acf549ad989` |
| core-scaling | `36c6d652cfa2874cf70bc91819c1d6ced68c44173820cd73865fd1ea96ec2991` |
| memory-scaling | `5648cb75cdb6889834e9f865669d5d3943a4b2278cd24467aae491703016b6eb` |

`review.scope` is left out of the manifest on purpose. The manifest lists its own `entry.yaml` under `sourceFiles`, so these digests change as soon as the review block is edited (fixed on the platform side in #207). The build key and the frozen receipts are unaffected: the build key excludes `review`, the context's `.dockerignore` ends with the two metadata patterns, and `registrationSha256`, `deploymentSha256` and `effectiveSha256` never see `review`.

## What was checked

Upstream code was read from the published `.crate` archives at the pinned versions on static.crates.io.

- **Pins and locks.** These all match the fixed Axum row in #31, with Cargo.lock checksums equal to the `entry.yaml` component digests: axum 0.8.9, tokio 1.54.1, tower-http 0.7.1, sqlx 0.9.1, validator 0.21.0, apalis 1.3.0, apalis-postgres 1.2.0 and object_store 0.14.2. bcrypt `=0.19.2` has the same checksum as Loco's lock. Rust 1.100.1 is pinned by dist SHA-256. The builder is `rust:1.100.1-slim-trixie` and the runtime is `distroless/cc-debian13:nonroot`, both by digest.
- **Build.** The Dockerfile verifies each crate SHA-256, vendors the crates and builds offline with `cargo build --release --locked`. There is no `[profile]` override, so the build uses stock LTO, no PGO and the system allocator. The image runs as UID 65532 and the binary is PID 1. `stage.py` refuses any drift between Cargo.lock and `artifacts.toml`.
- **Serving** (`src/main.rs`).
  - Tokio runs a multi-thread runtime with `worker_threads` frozen, and only the HTTP/1 feature is enabled.
  - TCP_NODELAY is set through the supported [`ListenerExt::tap_io`](https://docs.rs/axum/0.8.9/axum/serve/trait.ListenerExt.html) hook (`main.rs:157-164`). Graceful shutdown runs on SIGTERM.
  - The SQLx pool keeps `test_before_acquire(true)`, has a 2 s acquire timeout and disables statement logging ([pool options](https://github.com/transact-rs/sqlx/blob/v0.9.1/sqlx-core/src/pool/options.rs)).
  - Connections total 24: web 18, worker 5 and inspection 1, equal to `postgresqlMaxConnections`.
  - Logs are synchronous tracing JSON at info, carrying only the nginx request ID.
  - Readiness checks PostgreSQL and S3 within 750 ms.
- **Auth and isolation** (`src/auth.rs`, `src/directory.rs`, `src/work.rs`).
  - A token is 32 bytes from `getrandom`, encoded as unpadded base64url. Only its SHA-256 hex digest is stored. Expiry is 24 h, every request looks the token up with no last-used write, and logout deletes the token.
  - An unknown email runs bcrypt against a dummy cost-12 hash and returns the same `invalid_credentials` as a wrong password.
  - bcrypt cost 12 runs in `spawn_blocking` behind a semaphore with one permit per physical core, counted from `Cpus_allowed_list` and SMT siblings (`auth.rs:27-66`).
  - The organisation comes only from the path. Membership and grants are read inside the request transaction, with no cross-request cache. Every query binds `organisation_id`. Reports are scoped to their requester, and an attachment download checks parent visibility before it streams.
- **Jobs** (`src/jobs.rs`, `migrations/`). Checked against apalis-postgres 1.2.0's `queries/` and `src/` ([source](https://docs.rs/crate/apalis-postgres/1.2.0/source/)).
  - Enqueue inserts the stock envelope on the command connection, which is transactional, so a rolled-back command leaves no job. The stock trigger sends NOTIFY at commit.
  - `apalis.job_starts` is an atomic upsert capped at 3, so a fourth fetch settles as `Killed` without running the job. Reports guard on `attempt_number` under `FOR UPDATE`. When starts are exhausted, the report publishes `failed/generation_failed` and the job settles as `Killed`, which is the spec's mapping.
  - The 120 s limit is enforced by `timeout_at` and PostgreSQL `transaction_timeout`. Publication needs the job lock still held and `attempt_number` and `state` still matching, and each attempt gets a fresh object key.
  - Heartbeat is 1 s with ten missed beats allowed, batch 1, concurrency 1, matching the Apalis row in #31.
  - On SIGTERM the worker pauses, then drains, then stops. The ready file is published by rename.
- **Files.**
  - Uploads must be multipart with exactly one `file` part. The part is spooled chunk by chunk, with a 10,000,000-byte cap. The route body limit is 10,065,536 bytes, the same as nginx.
  - PDF, JPEG and PNG are detected by signature and must match the declared type. Text and CSV are told apart by the declared type.
  - Authorisation and lifecycle are checked before parsing and again at commit, and bytes are stored before metadata.
  - Downloads send an ASCII fallback and an RFC 8187 filename. Deleting a missing object succeeds.
  - object_store uses path style, `allow_http`, 5 MiB parts and one part in flight (see finding 2).
- **Reports and CSV.**
  - The idempotency key is a lowercase UUIDv4, and a key reused with changed criteria returns 409. The span may cover at most 366 days.
  - Generation reads in one `REPEATABLE READ READ ONLY` snapshot and orders rows by number, position, then ID text with `COLLATE "C"`.
  - csv-core 0.1.13 with `QuoteStyle::Necessary` quotes only for delimiter, quote, CR or LF. Formula prefixes are added before quoting, lines end in CRLF and the header is exact. Rows stream from a cursor, with no `COPY`.
- **Tuning.** All three receipts pass `wb.tuning.freeze.load_receipt` (seal, `registrationSha256`, registered values).
  - Every allocation froze the baseline (`selected: 0`): `tokio-threads` equal to the physical cores (6, 2 and 6), `db-pool` 12 and `apalis-concurrency` 1.
  - Each sweep used 7 of the allowed 12 configurations. The candidates are 1×, 2× and 4× physical cores, plus pool sizes within the 24-connection cap.
  - In the retained sweeps (`sweep.json`), finalists confirmed only 2000 in every allocation, and five of the six were classified storage-limited (see findings 2 and 3).

## Findings

1. **should-fix, needs a cross-entry ruling: [#212](https://github.com/TLB-Labs/web-benchmark/issues/212).**
   - Every write takes `SELECT … FOR UPDATE` on the tenant's organisation row (`src/work.rs:106-115`, `src/db.rs:73-76`). That includes notification mark-read (`src/notifications.rs:323`).
   - The contract requires only narrower locks (`contract/behaviour.md:210, 316, 328-329, 548`).
   - `FOR UPDATE` also blocks the `FOR KEY SHARE` lock taken by every foreign-key check against `organisations` ([PostgreSQL 18 row locks](https://www.postgresql.org/docs/18/explicit-locking.html#ROW-LOCK-COMPATIBILITY)), so worker inserts wait behind web writes.
   - Correctness is not affected, and the lock is disclosed. Loco, Laravel Rust and the Go entries do the same.
2. **should-fix, performance: [#213](https://github.com/TLB-Labs/web-benchmark/issues/213).**
   - Every upload, including report publication, goes through `put_multipart_opts`: three S3 requests even for objects far smaller than one part (`src/objects.rs:67-110`).
   - object_store 0.14.2's [`BufWriter::with_capacity`](https://docs.rs/object_store/0.14.2/object_store/buffered/struct.BufWriter.html) sends a single PUT below its capacity and still keeps one 5 MiB part in flight above it.
   - This is the likely cause of the storage-limited sweep.
   - The same issue covers the extra round trip in every read transaction: `BEGIN` followed by a separate `SET TRANSACTION` (`src/db.rs:57-61`), where [`Pool::begin_with`](https://docs.rs/sqlx/0.9.1/sqlx/struct.Pool.html#method.begin_with) does it in one statement.
   - Re-tune after both changes.
3. **should-fix, evidence: [#214](https://github.com/TLB-Labs/web-benchmark/issues/214).**
   - `SOURCE.md:3-4` still says the review is pending and that the entry has no frozen allocations.
   - It does not disclose that the baseline was chosen at a common 2000 rate under a storage limit, which #31 requires ("disclose the limit").
4. **disclosure, part of #214.**
   - Any error settling a reservation ends the worker process (`src/jobs.rs:259-263`, `:355-358`). SOURCE.md discloses the exit.
   - It does not disclose the consequence: nothing restarts the worker during scored phases, so background jobs stop for the rest of the attempt.

## Known limitations (to show with results)

- No login throttling, invitation email or email ownership verification (contract scope; disclosed).
- Axum 0.8.9 `serve` has no header-read or idle timeouts, so nginx owns them (disclosed).
- An S3 object can be left unused, with no automated cleanup: after a rolled-back attachment command, after a report attempt that lost publication, or as an incomplete multipart upload after a kill (disclosed).
- Enqueue writes into `apalis.jobs` directly, and settlement updates the Apalis 1.2.0 storage schema by hand. Any Apalis re-pin must recheck both (disclosed).
- Enqueue is transactional, which is stronger than enqueue-after-commit, so there is no commit-to-enqueue crash gap.
- Writes are serialised per organisation by the organisation row lock (#212).
- A settle error stops background jobs for the rest of a scored attempt (#214).
