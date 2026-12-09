# Axum on Tokio source record

## Previous frozen configurations

The entry implements all 50 operations in contract 1.1.0. The independent agent review requested changes. [Review record](../../../../reviews/axum/tokio/REVIEW.md)

| Allocation | Tokio threads | Web DB pool | Apalis concurrency | Confirmed arrivals/s | Sweep ID and receipt |
|---|---:|---:|---:|---:|---|
| baseline | 6 | 12 | 1 | 2,000 | [4c8057b754866ab2d4f907fa](https://github.com/TLB-Labs/web-benchmark/blob/9694d0cd6f2531561b8e3cef668a9a991ad5906e/tuning/axum/tokio/idiomatic-production/baseline.json) |
| core-scaling | 2 | 12 | 1 | 2,000 | [34f77e2e84fa457c0783dad0](https://github.com/TLB-Labs/web-benchmark/blob/9694d0cd6f2531561b8e3cef668a9a991ad5906e/tuning/axum/tokio/idiomatic-production/core-scaling.json) |
| memory-scaling | 6 | 12 | 1 | 2,000 | [3a8a91792e2c31752070b488](https://github.com/TLB-Labs/web-benchmark/blob/9694d0cd6f2531561b8e3cef668a9a991ad5906e/tuning/axum/tokio/idiomatic-production/memory-scaling.json) |

The prior sweeps selected candidate 0 (the registered baseline) at a common confirmed rate of 2,000 arrivals/s in every allocation. Five of six confirmed finalists were storage-limited. The baseline finalist at core scaling was database-limited. The common-rate tie-breaks retained the baseline.

The review fixes changed the build key. The entry awaits the batch re-tune and re-qualification.

## Registered tuning candidates

The web stage varies Tokio's `Builder::worker_threads` and the database stage
varies SQLx `PgPoolOptions::max_connections`. The worker stage compares one
versus two in-flight jobs using Apalis's `WorkerBuilderExt::concurrency`.
The PostgreSQL adapter keeps a fetch batch of one. Job work, heartbeats and
the listener share a five-connection worker pool. The largest web pool is
18 and inspection uses one, for 24 sessions under every allocation, which
is the runtime role cap. The existing aggregate CPU and memory cgroups
cover web, the worker and nginx.
[Tokio 1.54.1 runtime builder](https://docs.rs/tokio/1.54.1/tokio/runtime/struct.Builder.html#method.worker_threads) ·
[SQLx 0.9.1 pool options](https://github.com/transact-rs/sqlx/blob/v0.9.1/sqlx-core/src/pool/options.rs) ·
[Apalis 1.3.0 worker concurrency](https://docs.rs/crate/apalis/1.3.0/source/src/layers/mod.rs)

## Serving and build

- Axum 0.8.9 is a published stable release. A normal Axum router, request-parts
  extractor, and Tower middleware handle the HTTP lifecycle. Axum serves HTTP/1.1
  on a loopback Tokio listener. The listener hook enables TCP_NODELAY on accepted
  sockets. Nginx owns HTTP header, body and idle timeouts and bounded request
  buffering. Axum 0.8.9's serve API lacks upstream header-read and idle timeout
  configuration. SIGTERM and SIGINT trigger the supported graceful shutdown
  path. [Axum 0.8.9 release](https://github.com/tokio-rs/axum/releases/tag/axum-v0.8.9),
  [request-parts extractors](https://docs.rs/axum/0.8.9/axum/extract/trait.FromRequestParts.html),
  [listener hook](https://docs.rs/axum/0.8.9/axum/serve/trait.ListenerExt.html),
  [graceful shutdown](https://docs.rs/axum/0.8.9/axum/serve/struct.Serve.html#method.with_graceful_shutdown)
- Run one Tokio 1.54.1 multi-thread runtime per web process. The baseline worker
  thread count is the allocation's physical core count, with candidates in the
  manifest. Keep Tokio's standard scheduling and blocking pool. Tower HTTP
  0.7.1 reuses nginx's request ID. Capture synchronous operational JSON at INFO
  and above using tracing 0.1.44 and tracing-subscriber 0.3.23. Nginx emits the
  access record. Application failures use static messages and may log SQLSTATE.
  Request bodies, tokens, credentials, SQL statements and database error details
  are excluded. [Tokio runtime builder](https://docs.rs/tokio/1.54.1/tokio/runtime/struct.Builder.html),
  [Tower HTTP request ID](https://docs.rs/tower-http/0.7.1/tower_http/request_id/index.html),
  [tracing JSON formatter](https://docs.rs/tracing-subscriber/0.3.23/tracing_subscriber/fmt/format/struct.Json.html)
- The Rust 1.100.1 trixie builder and distroless Debian 13 C/C++ runtime are
  pinned to their linux/amd64 manifests. The runtime runs as UID and GID 65532.
  Use the ordinary Cargo release profile, Rust's standard system allocator and
  the compiler's stock LTO behavior, with PGO off. The stage script checks
  registry archives against Cargo.lock and the platform artifact lock. BuildKit
  uses the verified archives as a Cargo directory source with network access
  disabled. The target cache holds compiler outputs, and the binary is copied
  from the target directory in that build step. SQLx builds without a live
  database. [Rust image recipe](https://github.com/rust-lang/docker-rust/blob/628f444a067a4b097a8a1e720652bf3d0b5b22c5/stable/trixie/slim/Dockerfile),
  [distroless linux/amd64 image manifest](https://gcr.io/v2/distroless/cc-debian13/manifests/sha256:183a1ca2168a459d8579d0cbaa83b70e85a574616c44bee6f923f740f945756c),
  [Cargo source replacement](https://doc.rust-lang.org/1.100.1/cargo/reference/source-replacement.html),
  [Cargo release profile](https://doc.rust-lang.org/1.100.1/cargo/reference/profiles.html#release)

## Persistence and contract adapters

- SQLx 0.9.1 uses parameterised PostgreSQL statements and typed row mappings.
  Platform setup applies the canonical migrations, then runs the stock Apalis
  migrations and entry bookkeeping SQL under the preparation role. The manifest
  declares the dedicated Apalis schema and its extensions. Runtime startup
  performs no DDL. The entry uses the canonical business schema without index
  overlays or row-level security additions. Direct PostgreSQL pools use UTC,
  zero minimum, a two-second acquire deadline, default idle and lifetime limits,
  and acquire pings. The web baseline is 12 connections and its candidates
  reserve capacity for the queue. The worker shares five connections across
  Apalis, its listener and job work. Inspection uses one connection. The
  separate bookkeeping process uses at most two preparation-role connections.
  Map bigint IDs to Rust i64 and serialize them as decimal
  strings. Keep full PostgreSQL timestamp precision for sorting and truncate
  the representation to milliseconds. [SQLx 0.9.1 project](https://github.com/transact-rs/sqlx/tree/v0.9.1),
  [pool defaults and liveness checks](https://github.com/transact-rs/sqlx/blob/v0.9.1/sqlx-core/src/pool/options.rs),
  [PostgreSQL type mappings](https://github.com/transact-rs/sqlx/blob/v0.9.1/sqlx-postgres/src/types/mod.rs)
- Use an application validation adapter with validator 0.21.0 length checks,
  Serde's JSON visitor for duplicate keys and typed JSON, the canonical
  time-zone inventory, and operation-specific field and parameter rules. The
  adapter keeps failure classification and authorization precedence aligned
  with the contract. The clock adapter validates the platform's injected
  business instant. Identity and activity timestamps use wall time.
  [validator length implementation](https://docs.rs/validator/0.21.0/validator/trait.ValidateLength.html),
  [Serde map visitor](https://docs.rs/serde/1.0.229/serde/de/trait.MapAccess.html),
  [business contract](../../../../contract/behaviour.md)
- The Axum request extractor resolves the opaque bearer digest in PostgreSQL on
  every protected request. The entry uses 32 OS-random bytes, canonical unpadded
  URL-safe encoding and SHA-256 of the encoded token. Sessions expire after 24
  hours and token reads make no last-used write. Membership and grants are read
  fresh from the organisation in the path. Queries use explicit organisation
  keys on records and joins. Lists use one read-only repeatable-read snapshot
  for authorization, count and page. [getrandom](https://docs.rs/getrandom/0.4.3/getrandom/fn.fill.html),
  [base64](https://docs.rs/base64/0.22.1/base64/engine/general_purpose/constant.URL_SAFE_NO_PAD.html),
  [SHA-256](https://docs.rs/sha2/0.11.3/sha2/type.Sha256.html),
  [PostgreSQL snapshot isolation](https://www.postgresql.org/docs/18/transaction-iso.html)
- Axum pins bcrypt 0.19.2 for reuse by Loco, at cost 12. Axum emits portable
  `$2b$12$` hashes and verifies the seeded portable hashes. The wire check enforces the
  72-byte maximum before the crate sees the password, including the valid
  72-byte boundary. The Tokio blocking
  task holds a semaphore permit through completion, including if its caller
  disconnects. Count the available physical cores from Linux's effective
  process affinity and SMT sibling groups. An unknown email does one bcrypt
  verification before returning the same error as a wrong password. Login
  throttling, invitation email and email ownership verification are outside
  the contract. [bcrypt 0.19.2](https://docs.rs/bcrypt/0.19.2/bcrypt/),
  [Tokio blocking tasks](https://docs.rs/tokio/1.54.1/tokio/task/fn.spawn_blocking.html),
  [Linux CPU topology](https://docs.kernel.org/6.18/admin-guide/cputopology.html),
  [Linux proc status](https://docs.kernel.org/6.18/filesystems/proc.html)
- Directory commands serialize on the organisation row, re-read current grants
  inside the write transaction and apply version, lifecycle and delegation
  rules. A membership update also locks the target membership for coordination
  with assignment commands. Registration and invitation creation first take a
  transaction advisory lock on a hash of the normalised email. Registration
  locks affected organisation rows in ascending numeric ID order. Activity
  records and public mutations commit together, including invitation activation.
  [PostgreSQL row and advisory locks](https://www.postgresql.org/docs/18/explicit-locking.html)

## Work hierarchy

- Axum method routers use the existing bearer extractor and problem adapter.
  Transition handlers decode the bounded body once, check the permission for a
  recognized action, and then apply media type and field validation. The wire
  adapter preserves omitted versus null patch fields. Chrono 0.4.45 checks
  calendar dates and offsets and SQLx binds schedules as typed UTC instants.
  Schedule combinations are validated before version checks, as decided on
  issue #41. [Axum 0.8.9 routing](https://docs.rs/axum/0.8.9/axum/routing/index.html),
  [validator 0.21.0 length rules](https://docs.rs/validator/0.21.0/validator/trait.ValidateLength.html),
  [Chrono 0.4.45 RFC 3339 parsing](https://docs.rs/chrono/0.4.45/chrono/struct.DateTime.html#method.parse_from_rfc3339),
  [SQLx 0.9.1 PostgreSQL time types](https://github.com/transact-rs/sqlx/blob/v0.9.1/sqlx-postgres/src/types/chrono/datetime.rs),
  [issue #41 decisions](https://github.com/TLB-Labs/web-benchmark/issues/41)
- A single SQLx transaction-start statement opens each read-only
  repeatable-read transaction. These cover membership and grants, target
  visibility, counts, pages, shallow references, previews and roll-ups. SQLx
  QueryBuilder binds filter values. List, roll-up and report reads use the union
  of owned and assigned work order IDs from the canonical owner and assignee
  indexes. The set lets PostgreSQL check assignments once per lookup instead of
  once per candidate order on Enterprise (#186). Point reads keep the
  ownership and assignment check for the requested order. Literal search escapes LIKE metacharacters
  and uses the canonical ASCII-folded, C-collated index expressions. PostgreSQL
  sums rounded task values exactly. It also converts one startup-validated
  `WB_BUSINESS_NOW` instant to the organisation's current local date per
  work order response. Command and activity timestamps use ordinary UTC time.
  [SQLx 0.9.1 QueryBuilder](https://github.com/transact-rs/sqlx/blob/v0.9.1/sqlx-core/src/query_builder.rs),
  [canonical query mappings](../../../../schema/README.md#query-mappings),
  [PostgreSQL 18 snapshots](https://www.postgresql.org/docs/18/transaction-iso.html#XACT-REPEATABLE-READ),
  [pattern matching](https://www.postgresql.org/docs/18/functions-matching.html),
  [aggregate types](https://www.postgresql.org/docs/18/functions-aggregate.html),
  [time-zone conversion](https://www.postgresql.org/docs/18/functions-datetime.html#FUNCTIONS-DATETIME-ZONECONVERT)
- Work writes take a shared organisation row lock before refreshing grants.
  Work order and task commands lock the work order before checking versions,
  position and lifecycle. The project lock protects committed value. Customer
  locks coordinate archiving with project creation and restoration. Assignment and schedule commands lock affected
  membership rows in numeric ID order and use strict endpoints for the
  half-open overlap check. Work order creation uses `UPDATE … RETURNING` on
  the organisation's counter within the create transaction. Versions, cascaded
  changes, activity records and any queue inserts commit together. Task deletion
  preserves comment and attachment ancestry and enqueues deletion of each original
  attachment object.
  [SQLx 0.9.1 transactions](https://github.com/transact-rs/sqlx/blob/v0.9.1/sqlx-core/src/transaction.rs),
  [PostgreSQL 18 row locks](https://www.postgresql.org/docs/18/explicit-locking.html#LOCKING-ROWS),
  [PostgreSQL 18 UPDATE](https://www.postgresql.org/docs/18/sql-update.html),
  [PostgreSQL 18 timestamp types](https://www.postgresql.org/docs/18/datatype-datetime.html)

## Comments, attachments and reads

- The Axum 0.8.9 `Multipart` extractor uses Multer 3.1.0 and yields parts in
  wire order, including repeated and extra names. The attachment handler rejects
  duplicate or unexpected parts with 422. It validates the filename returned by
  `Field::file_name` without additional path stripping. Names containing path
  separators or control characters are rejected. `Field::content_type` exposes
  the parsed file media type and its parameters, which the handler validates
  before storing the canonical type. The entry decodes parent fields as strict
  UTF-8 and disregards their declared media type. To avoid Multer's lossy text
  decoding, it reads the parent bytes through the same Axum field streaming API
  used for files. The attachment route raises the Axum body limit to match
  nginx's 10,065,536-byte envelope and enforces the 10,000,000-byte file limit
  as chunks arrive. The entry uses the stock multipart API for framing, names,
  media types and chunks.
  [Axum Multipart source](https://github.com/tokio-rs/axum/blob/axum-v0.8.9/axum/src/extract/multipart.rs),
  [Multer 3.1.0 field API](https://docs.rs/multer/3.1.0/multer/struct.Field.html),
  [contract 1.1.0 decision](https://github.com/TLB-Labs/web-benchmark/issues/122)
- The report list, contributions and activity log use repeatable-read snapshots.
  Contribution pages resolve the required parent before pagination. Activity
  resolves current visibility from retained work ancestry, and removes membership
  email at read time where the actor lacks `manage_memberships`. Full work
  visibility admits work activity by type. Restricted reads use organisation-
  scoped visible ID sets, and both scopes count activity before resolving page
  actor names. The dashboard
  counts only the visible active hierarchy using one observation instant.
  Comments and attachments recheck lifecycle under the work order lock,
  or the project lock for a project attachment. Uploads spool and contact S3 outside the write transaction,
  then check current grants, visibility and lifecycle again before storing
  metadata and activity. [PostgreSQL 18 transactions](https://www.postgresql.org/docs/18/transaction-iso.html)
- `object_store` 0.14.2 uses the configured RustFS endpoint, path-style
  addressing, HTTP for the private endpoint and SDK checksum defaults. It
  uses a single PUT for objects up to 5 MiB and one 5 MiB part in flight
  for larger uploads. It reads the known length from a seekable temporary
  file and streams GET bodies through Axum. The S3 request
  timeout is 125 seconds to permit a healthy worker to finish within its
  independent 120-second attempt limit. The connect timeout is five seconds.
  Each deletion job owns one key, so the entry uses the SDK's documented
  single-object DELETE option. The prototype used the SDK's default bulk
  delete operation, which sends a POST even for one key. HTTP readiness checks
  PostgreSQL and the configured bucket with read-only queries under one 750 ms deadline.
  Completed objects may remain unused if S3 accepts a write before an attachment
  command rolls back or a report attempt loses publication. A killed process can
  also leave incomplete multipart uploads. There is no automated cleanup for
  either case. [object_store 0.14.2 S3 builder](https://docs.rs/object_store/0.14.2/object_store/aws/struct.AmazonS3Builder.html),
  [multipart writer](https://docs.rs/object_store/0.14.2/object_store/struct.WriteMultipart.html),
  [RustFS client prototype](https://github.com/TLB-Labs/web-benchmark/issues/27)

## Queue and reports

- One dedicated Tokio process runs one Apalis worker for the `business-jobs`
  queue with a batch of one and one job at baseline, PostgreSQL LISTEN, a one-second heartbeat
  and ten missed beats. Queue inspection groups the physical queue by the
  notification, file deletion or report kind in its Apalis metadata. Each worker
  process registers with a fresh ID, then publishes the platform ready file by
  rename. On SIGTERM or SIGINT, Apalis's `run_with_ctx` pauses task acceptance
  while keeping heartbeats active until the running task finishes. The platform
  enforces the 30-second process group deadline. Database and S3 clients use the
  supplied endpoints, including when the platform redirects a replacement worker.
  [Apalis 1.3.0](https://docs.rs/apalis/1.3.0/apalis/),
  [apalis-postgres 1.2.0](https://docs.rs/apalis-postgres/1.2.0/apalis_postgres/),
  [recovery prototype](https://github.com/TLB-Labs/web-benchmark/issues/29)
- The PostgreSQL adapter's public task sink opens its own transaction. The entry
  inserts the adapter's JSON task envelope using parameterised SQL on the
  command's connection. The stock PostgreSQL trigger wakes the worker on commit.
  Stock Apalis reserves jobs and recovers orphaned reservations. Its default
  result persistence writes through a separate transaction. The entry uses
  `Config::persist_results(false)` to settle the same reservation inside the
  transaction that publishes notification batches or reports. The application
  writes the result and retry delay into the pinned Apalis job row. These
  integrations depend on the released adapter's storage schema and need
  re-verification at any Apalis re-pin. Its stock migrations need hstore and
  pgcrypto, which bookkeeping installs inside the dedicated Apalis schema
  before running the migrations.
  [adapter configuration](https://docs.rs/apalis-postgres/1.2.0/apalis_postgres/struct.Config.html),
  [adapter source, including persistence and migrations](https://docs.rs/crate/apalis-postgres/1.2.0/source/)
- An atomic PostgreSQL guard records starts on the report row or
  `apalis.job_starts`. Recovery settles a job with three recorded starts
  without invoking its effect a fourth time. Unsuccessful retryable attempts
  have a two-second delay. Attempts have a Tokio monotonic 120-second limit
  with a PostgreSQL transaction timeout for in-flight SQL. Exhaustion records
  Apalis `Killed` and sets a running report to `failed`. Notification writes
  retain uniqueness by organisation, command and recipient. File deletion
  can replay safely after S3 has removed the object. An unexpected error
  settling a reservation stops the worker so Apalis can recover the reservation
  after replacement. Scored phases do not restart the worker, so notification,
  file deletion and report jobs stop for the rest of the attempt. Completed
  and terminal queue rows are retained.
  [PostgreSQL 18 transaction timeout](https://www.postgresql.org/docs/18/runtime-config-client.html#GUC-TRANSACTION-TIMEOUT)
- The unique report idempotency key serialises concurrent requests for that key.
  Notification mark-read updates only the caller's unread rows without an
  organisation row lock.
  Report generation reads requester eligibility, visible work and captured local
  date criteria in one repeatable-read snapshot, streaming rows into the
  temporary CSV file. The CSV writer uses CRLF and necessary quoting and the
  application prefixes formula-leading text cells. Each generation attempt
  gets a fresh key. Publication requires the current attempt and reservation
  and commits the terminal notification with the report. An inactive requester
  receives no terminal notification. The report and its object are retained
  without expiry. [csv 1.4.0](https://docs.rs/csv/1.4.0/csv/struct.WriterBuilder.html),
  [report contract](../../../../contract/behaviour.md#reports-and-csv)

## Activity pagination

- SQLx sums exact counts for disjoint visibility branches. Scoped work order and project IDs are computed once per statement, and the ordered page is selected before joining actor names. [Canonical index overlay](../../../../schema/index-overlays/v2.json)
