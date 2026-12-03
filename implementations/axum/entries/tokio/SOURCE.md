# Axum on Tokio source record

Independent agent review is pending. This entry covers identity, organisation
settings, memberships, roles, customers, projects, work orders and tasks.
Its build-phase compliance scope lists those operations. The configuration has no tuning trials or frozen allocations.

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
  Canonical migrations are applied before the entry's no-op bookkeeping
  command. Runtime startup performs no DDL. There are no bookkeeping exclusions,
  index overlays or row-level security additions. PostgreSQL connections use
  UTC and a direct, capped pool, with zero minimum, a two-second acquire deadline,
  default idle and lifetime limits, and acquire pings enabled. No overflow or
  queue pool is active. Map bigint IDs to Rust i64 and serialize them as decimal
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
- Read-only repeatable-read transactions cover membership and grants, target
  visibility, counts, pages, shallow references, previews and roll-ups. SQLx
  QueryBuilder binds filter values and shares the work order visibility
  predicate across the hierarchy. Literal search escapes LIKE metacharacters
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
- Work writes take the organisation row lock, resolve current grants and
  visibility under that lock, then lock the project before checking and
  changing committed value. Assignment and schedule commands lock affected
  membership rows in numeric ID order and use strict endpoints for the
  half-open overlap check. Work order creation uses `UPDATE … RETURNING` on
  the organisation's counter within the create transaction. Versions, cascaded
  changes and activity records commit together. Task deletion activity preserves
  parent references and records attachment metadata and comment authors. The
  commit sites identify where future delivery hooks belong.
  [SQLx 0.9.1 transactions](https://github.com/transact-rs/sqlx/blob/v0.9.1/sqlx-core/src/transaction.rs),
  [PostgreSQL 18 row locks](https://www.postgresql.org/docs/18/explicit-locking.html#LOCKING-ROWS),
  [PostgreSQL 18 UPDATE](https://www.postgresql.org/docs/18/sql-update.html),
  [PostgreSQL 18 timestamp types](https://www.postgresql.org/docs/18/datatype-datetime.html)

## Queue and storage pins

- Apalis 1.3.0 with its PostgreSQL adapter 1.2.0 is pinned for the jobs ticket.
  The planned integration uses transactional enqueue, a one-second heartbeat,
  ten missed beats, batch and concurrency one, and at most three starts with a
  durable PostgreSQL attempt guard. The manifest has a null queue and no workers
  during this build phase. [Apalis 1.3.0](https://docs.rs/apalis/1.3.0/apalis/),
  [PostgreSQL adapter 1.2.0](https://docs.rs/apalis-postgres/1.2.0/apalis_postgres/),
  [recovery prototype](https://github.com/TLB-Labs/web-benchmark/issues/29)
- object_store 0.14.2 with its AWS feature is pinned for the storage ticket.
  The planned integration uses the path-style RustFS endpoint, supports
  private cleartext loopback transport, keeps SDK checksum defaults and bounds
  multipart uploads to one in-flight 5 MiB part. RustFS participates in the
  Small restore. Readiness checks PostgreSQL, the sole dependency of the
  implemented HTTP operations. [object_store S3 builder 0.14.2](https://docs.rs/object_store/0.14.2/object_store/aws/struct.AmazonS3Builder.html),
  [RustFS client prototype](https://github.com/TLB-Labs/web-benchmark/issues/27)
