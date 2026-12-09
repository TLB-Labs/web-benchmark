# Loco 1.4.0 on Tokio

The `loco/tokio` entry uses the published stable `loco-rs` 1.4.0 crate. The crate's VCS record identifies commit `34fe822243e8dff5420ac1afdde893e165e99b64`. The manifest records the release SHA-256, the Linux amd64 image manifest digests, the contract pin and the committed Cargo lock. Every registry archive and the contract time-zone inventory are checked against the artifact lock before the network-disabled image build. The builder verifies the archives again before installing the local Cargo directory source. Only the release binary and production configuration go into the Debian 13 distroless image as UID and GID 65532. [Published Loco crate][loco-crate] · [Loco Docker template][docker-template] · [Cargo source replacement][cargo-sources] · [Official Rust images][rust-image] · [Distroless Debian 13 images][distroless]

## Previous frozen configurations

The entry implements the full contract. The independent agent review requested changes. [Review record](../../../../reviews/loco/tokio/REVIEW.md)

| Allocation | Tokio threads | Web DB pool | Loco queue workers | Confirmed arrivals/s | Sweep ID and receipt |
|---|---:|---:|---:|---:|---|
| baseline | 6 | 12 | 1 | 4,000 | [fa774f2218b1899cd912d42c](https://github.com/TLB-Labs/web-benchmark/blob/9694d0cd6f2531561b8e3cef668a9a991ad5906e/tuning/loco/tokio/idiomatic-production/baseline.json) |
| core-scaling | 2 | 12 | 1 | 2,437 | [0f311f6104d3a4d10938749a](https://github.com/TLB-Labs/web-benchmark/blob/9694d0cd6f2531561b8e3cef668a9a991ad5906e/tuning/loco/tokio/idiomatic-production/core-scaling.json) |
| memory-scaling | 6 | 12 | 1 | 2,109 | [14d5f2b067d549f9105db84b](https://github.com/TLB-Labs/web-benchmark/blob/9694d0cd6f2531561b8e3cef668a9a991ad5906e/tuning/loco/tokio/idiomatic-production/memory-scaling.json) |

Every finalist in the prior sweeps was database-limited. The common-rate comparisons retained candidate 0 (the registered baseline) on the 5% tie-breaks.

The review fixes changed the build key. The entry awaits the batch re-tune and re-qualification.

## Registered tuning candidates

The web stage varies `TOKIO_WORKER_THREADS` and the database stage varies
Loco's SeaORM `database.max_connections`. The worker stage compares one
versus two job slots using the PostgreSQL queue's `num_workers` setting.
The web business pool reaches 15. The web queue, worker business pool,
worker queue and inspector add 2, 2, 4 and 1 respectively, for 24 sessions
under all allocations. Queue concurrency shares its existing pools and
runs within the aggregate application CPU and memory cgroup.
[Tokio 1.54.1 runtime builder](https://docs.rs/tokio/1.54.1/tokio/runtime/struct.Builder.html#method.worker_threads) ·
[Loco 1.4.0 database options](https://docs.rs/crate/loco-rs/1.4.0/source/src/config.rs) ·
[Loco 1.4.0 PostgreSQL queue options](https://docs.rs/crate/loco-rs/1.4.0/source/src/config/queue.rs)

## HTTP and configuration

- The REST template's `Hooks`, `AppContext`, `AppRoutes` and production YAML configure and boot the implementation. Controllers are ordinary Axum handlers on Loco's router. The serve hook binds the platform's loopback address, enables `TCP_NODELAY` through Axum's listener extension and uses Loco's shutdown signal and hook. Shared nginx sets the external HTTP limits, keep-alive and timeouts. No on-shutdown hook closes the pool before in-flight requests drain. [Loco REST template][app-template] · [Loco production template][production-template] · [Loco boot][loco-boot] · [Loco Hooks][loco-hooks] · [Axum listener extension][axum-listener] · [nginx configuration](../../../../platform/src/wb/runtime/nginx/)
- Production uses synchronous operational JSON logging at info and above. The custom span records only a 32-hex-digit ingress request ID. It replaces Loco's request ID and logger middleware, whose span includes the URI and user agent and uses a fallback when the request ID is absent. The platform records HTTP access at nginx. SQL logging, ETag processing and compression are disabled. A **10,065,536-byte** limit replaces Loco's default 2 MB payload limit and matches the ingress envelope. The JSON decoder applies the same byte cap to its bounded input. The live route checks process health. The ready route checks both PostgreSQL pools and lists a reserved S3 prefix under one 750 ms timeout. [Loco middleware][loco-middleware] · [Loco logger span](https://docs.rs/crate/loco-rs/1.4.0/source/src/controller/middleware/logger.rs) · [Loco payload limit][loco-limit] · [Loco logging][loco-logging]
- The contract's strict wire decoder rejects duplicate keys at every depth. It performs normalization, shape checks and error ordering before mapping failures to RFC 9457. Loco's `ValidatorTrait` wraps the pinned validator crate for scalar lengths. The application owns the contract's term-specific wire checks, permission precedence and 422 response mapping because the stock Loco validation extractor returns 400. The checked time-zone inventory comes from the contract. The business clock adapter loads the platform observation instant separately from wall-clock command and authentication timestamps. [Loco validation adapter][loco-validation] · [Loco validation extractor][loco-validator] · [Serde visitor][serde-visitor] · [RFC 9457][rfc9457] · [Contract rules](../../../../contract/behaviour.md)

## PostgreSQL and organisation isolation

- SeaORM 2.0.4 uses SQLx 0.9.1 and the canonical PostgreSQL initialisation. The entities use bigint identities, offset-aware timestamps and composite organisation-owned relations for membership roles, role grants and activity actors. SeaORM schema sync and Loco boot migrations, truncation and recreation are disabled. The platform’s preparation command runs the Loco migrator and queue setup under the preparation role. It excludes the migration ledger, the native queue table and the job-attempt table from canonical schema comparison. Runtime boot uses Loco’s public context and run hooks because its convenience boot method also runs queue DDL. [Loco boot][loco-boot] [Loco migrations][loco-migrations] · [SeaORM composite relations][seaorm-relations] · [SeaORM migrations][seaorm-migration] · [Canonical schema](../../../../schema/README.md)
- The web pool uses a one-connection minimum, a baseline maximum of 12, 2 seconds to acquire a connection and a 600-second idle timeout. These replace the template's 500 ms durations. The max connection and Tokio thread sweeps are declared in the manifest. The platform supplies the database URL and credentials directly to the process. [Loco database configuration][loco-db-config] · [Loco connection setup][loco-connect] · [SQLx pool options][sqlx-pool] · [Tokio runtime configuration][tokio-runtime]
- Active membership and grants are read from PostgreSQL for each authorised request. SeaORM scopes organisation-owned lookups and joins. Lists count, page and read grants in one read-only repeatable-read transaction, with a bounded batch query for grants and SQL ordering by timestamp and ASCII decimal ID. The implementation owns this policy because Loco's organisation scoping helpers do not automatically scope joins or implement grant delegation. [Loco multi-tenancy guide][loco-tenancy] · [SeaORM transactions][seaorm-tx] · [PostgreSQL isolation][postgres-isolation]
- Directory commands hold an exclusive lock on the organisation row, then refresh membership and grants, resolve paths and references, compare versions and apply guards. Registration and membership creation take an email transaction advisory lock before any organisation lock. Activation locks multiple organisations in numeric ID order and refreshes pending memberships under those locks. The expression-index lookup, advisory lock and unfinished work predicate are PostgreSQL-specific queries through SeaORM. Activity records commit in the same transaction with a single command timestamp and only changed public values. [PostgreSQL locking][postgres-locks] · [PostgreSQL expression indexes][postgres-indexes] · [Contract rules](../../../../contract/behaviour.md)

## Customers, projects, work orders and tasks

- Loco mounts each collection and item through its existing controller routes. Typed inputs use the strict JSON and query decoders before Loco validation. Transition action permissions use the same duplicate-rejecting decode and precede media and field validation when the action is known. Chrono verifies Gregorian dates and timestamps after the wire shape check. [Loco routes][loco-routes] · [Loco validation adapter][loco-validation] · [Chrono 0.4.45][chrono]
- SeaORM entities map canonical bigint identities and composite organisation-owned edges. SQL predicates apply visibility to the hierarchy before filtering and paging. Read-only repeatable-read transactions cover fresh membership and grants, target visibility, totals, pages, shallow references, roll-ups and previews. Membership references are batched for pages and previews. Literal search binds escaped patterns against the canonical ASCII-folded expression. Aggregates use exact task-level rounding in PostgreSQL, with sums read as decimal text and compared as integers for budget checks. [SeaORM query selection][seaorm-select] · [SeaORM composite relations][seaorm-relations] · [SeaORM transactions][seaorm-tx] · [PostgreSQL isolation][postgres-isolation] · [PostgreSQL pattern matching][postgres-like] · [PostgreSQL aggregate functions][postgres-aggregates] · [Canonical query mappings](../../../../schema/README.md#query-mappings)
- Work writes take a shared organisation row lock before refreshing grants. Work order and task commands lock the work order before checking versions, position and lifecycle. The project lock protects committed value. Customer locks coordinate archiving with project creation and restoration. Assignment and scheduling lock affected memberships in numeric ID order. PostgreSQL compares schedule endpoints at stored precision. The work order counter advances with `UPDATE … RETURNING` in the order's create transaction. SeaORM dirty fields drive versioned edits. Cascades and activity records commit in the same transaction, and deletion activity retains the enclosing work order and parent references. The command prepares the notification recipients and copied titles inside the transaction, then enqueues the batch after commit. [SeaORM ActiveModel][seaorm-active] · [PostgreSQL locking][postgres-locks] · [PostgreSQL UPDATE][postgres-update] · [PostgreSQL timestamp precision][postgres-time] · [Work lifecycle decision](https://github.com/TLB-Labs/web-benchmark/issues/41)
- Work order responses use one observation instant and the organisation's current time zone from the transaction. PostgreSQL converts the instant to the local calendar date used for both overdue filters and fields. `WB_BUSINESS_NOW` supplies the platform instant when set, and each response uses the wall clock otherwise. [PostgreSQL time-zone conversion][postgres-zone] · [Contract rules](../../../../contract/behaviour.md)

## Sessions

- The custom Axum request-parts extractor on Loco's context reads the opaque token repository on every protected request. Tokens use 32 operating-system random bytes, canonical unpadded base64url, SHA-256 of the encoded bearer, and a 24-hour wall-clock expiry. A failed unknown-email sign-in runs the same cost-12 verification as an existing user. The shared bcrypt pin produces portable `$2b$` hashes. Tokio runs hashing and verification on its blocking pool behind a semaphore sized by Linux CPU affinity and physical-core sibling lists. The blocking closure holds its permit through completion. [Axum extractor][axum-extractor] · [getrandom][getrandom] · [RFC 4648][rfc4648] · [bcrypt crate][bcrypt] · [Tokio blocking tasks][tokio-blocking] · [Linux CPU topology][cpu-topology]
Login throttling, invitation email and email ownership verification are outside the contract.

## Collaboration and files

- The SeaORM activity query matches work by record type for members with
  `see_all_work` and uses visible IDs for restricted work and report history.
- Comments and attachments resolve their parent using the same visibility queries as the work hierarchy. Writes check lifecycle under the work order lock, or the project lock for a project attachment, and append activity records in the same transaction. Comment edits record empty before and after objects. The activity log resolves surviving ancestry with organisation-scoped subqueries. The dashboard reads visible counts and a single local overdue date in one repeatable-read snapshot. [SeaORM query selection][seaorm-select] · [PostgreSQL isolation][postgres-isolation] · [Contract rules](../../../../contract/behaviour.md)
- The upload handler calls Axum 0.8.9’s standard `Multipart` extractor after checking membership and collection permission. Its Multer 3.1.0 parser exposes each part in order, supplies the filename as UTF-8 with quoted escaping handled, and leaves path components for application validation. The handler returns 422 for duplicate or unexpected parts and validates the delivered basename. The standard `content_type()` API provides the parsed media type with parameters, which the handler validates with the signature. Text fields must be UTF-8. The handler streams into an anonymous temporary spool and checks the byte limit and signature before opening an object. [Axum multipart extractor][axum-multipart] · [Multer field API][multer-field] · [Multer disposition parsing][multer-disposition] · [Parser decision](https://github.com/TLB-Labs/web-benchmark/issues/122)
- The entry uses the OpenDAL 0.58.2 S3 stream path verified by #27. Loco’s `upload_stream` calls the writer without options, and Small compliance verifies Content-Type on the stored object. The public `after_context` hook installs Loco’s native `OpendalAdapter` and shares the configured operator with the upload helper, which calls `writer_with().content_type(...)` on the same S3 client. The source file is a seekable spool and OpenDAL sets the lengths of individual S3 requests. The same operator opens the download stream and reads its GET metadata before returning headers. This uses OpenDAL’s stream metadata accessor because Loco’s `BytesStream` exposes only the bytes. The download rejects a length mismatch without a separate HEAD request. Deletion uses Loco’s stock storage API. Both paths use OpenDAL's retry layer with its default jitter, default path-style addressing and default checksums. The endpoint, region, bucket and credentials come from the runtime. The implementation serves the canonical media type from PostgreSQL and preserves the existing object bytes. Upload stores a fresh key first, then rechecks the parent and permission under the write lock before publishing metadata. Deletion removes metadata immediately and queues the original key for idempotent deletion. Failed metadata commits and abandoned report attempts can leave unused objects in storage. Object reclamation is manual. [Loco AWS driver][loco-aws] · [Loco OpenDAL stream adapter][loco-opendal] · [Loco context storage hook][loco-hooks] · [OpenDAL writer options][opendal-writer] · [OpenDAL stream metadata][opendal-reader] · [OpenDAL S3][opendal-s3] · [Storage prototype](https://github.com/TLB-Labs/web-benchmark/issues/27)

## Workers, notifications and reports

- Loco’s PostgreSQL backend polls every second with one handler slot at baseline, two retries with 2-second exponential backoff, heartbeats during execution, and a one-minute reaper age swept every five seconds. The worker’s business pool is 1–2 connections. The web queue pool is 1–2 and the worker queue pool is 1–4, both with a five-second connect timeout and a 60-second idle timeout. The web uses up to 12 business connections at baseline and up to 15 during the sweep, leaving a connection for queue inspection within the 24-connection allocation. Both worker pools use the supplied `WB_DATABASE_URL`. Queue inspection uses one read-only count query on `pg_loco_queue` and the worker publishes its ready marker by rename after registration and both PostgreSQL pings. SIGTERM closes Loco’s intake and lets the current handler settle under the platform’s 30-second process deadline. [Loco PostgreSQL queue][loco-queue] · [Loco worker options][loco-queue-config] · [Queue recovery decision](https://github.com/TLB-Labs/web-benchmark/issues/29)
- Loco's PostgreSQL queue enqueues through its own pool, so commands enqueue after commit. A transactional outbox would close the crash gap by recording the enqueue intent in the business transaction. A crash or failed enqueue after commit can leave a report queued, drop a notification batch, or leave an inaccessible object in storage. The handler retries use the native queue. The application’s PostgreSQL attempt guard counts starts because Loco increments its retry counter on returned errors. An exhausted delivery returns a worker error without starting another effect and can consume any remaining native retry slots before Loco records terminal failure. The entry retains finished rows and job-attempt rows. Loco provides opt-in queue retention through `RunOpts.retention`, which this entry leaves unset. The native queue uses heartbeats rather than a per-reservation token on acknowledgement. A live worker that loses heartbeat access for an entire lease can therefore overlap a redelivery. Report attempt numbers fence publication, and notification writes are transactional, guarded and conflict-safe. [Loco worker registration][loco-worker] · [Loco queue][loco-queue] · [Loco retention](https://docs.rs/crate/loco-rs/1.4.0/source/src/bgworker/sql.rs) · [Loco retry and heartbeat loop][loco-retry] · [PostgreSQL transaction timeout][postgres-timeout] · [Queue recovery decision](https://github.com/TLB-Labs/web-benchmark/issues/29)
- Notifications snapshot command recipients and event titles, then insert an entire batch in one SeaORM transaction using the canonical command and recipient uniqueness constraint. A redelivery uses the same command ID. The unique report idempotency key serialises concurrent requests for that key and preserves the time zone captured by the first request. Notification mark-read updates only the caller's unread rows without an organisation row lock. Workers stream a parameterised CSV projection from one repeatable-read snapshot of current requester eligibility and work visibility. A wall-clock deadline and transaction timeout bound each attempt to 120 seconds. Each attempt has its own S3 key. Publication locks the report, verifies the current attempt, and commits the terminal report and its eligible notification together. [SeaORM transactions][seaorm-tx] · [SeaORM query streaming][seaorm-stream] · [CSV writer][csv-writer] · [PostgreSQL isolation][postgres-isolation]

## Activity pagination

- SeaORM counts disjoint activity visibility branches. For restricted visibility, the owner and assignee lookups produce work order IDs with a union. A union of the matching activity branches selects the ordered page IDs before loading its records and actors in the same snapshot. [Canonical index overlay](../../../../schema/index-overlays/v2.json)

[loco-crate]: https://crates.io/crates/loco-rs/1.4.0
[docker-template]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/loco-gen/src/templates/deployment/docker/docker.t
[cargo-sources]: https://doc.rust-lang.org/1.100.1/cargo/reference/source-replacement.html
[rust-image]: https://hub.docker.com/layers/library/rust/1.100.1-slim-trixie/images/sha256-6a8589f7477584a6dc4e8a573a3469fd8ce973e6c8124089da5bf37820d1c780
[distroless]: https://github.com/GoogleContainerTools/distroless#debian-13-trixie
[app-template]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/loco-new/base_template/src/app.rs.t
[production-template]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/loco-new/base_template/config/production.yaml.t
[loco-boot]: https://docs.rs/crate/loco-rs/1.4.0/source/src/boot.rs
[loco-hooks]: https://docs.rs/crate/loco-rs/1.4.0/source/src/app.rs
[axum-listener]: https://docs.rs/axum/0.8.9/axum/serve/trait.ListenerExt.html
[loco-routes]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/controller/routes.rs
[loco-middleware]: https://docs.rs/crate/loco-rs/1.4.0/source/src/controller/middleware/mod.rs
[loco-limit]: https://docs.rs/crate/loco-rs/1.4.0/source/src/controller/middleware/limit_payload.rs
[loco-logging]: https://docs.rs/crate/loco-rs/1.4.0/source/src/logger.rs
[loco-validation]: https://docs.rs/crate/loco-rs/1.4.0/source/src/validation.rs
[loco-validator]: https://docs.rs/crate/loco-rs/1.4.0/source/src/controller/extractor/validate.rs
[chrono]: https://docs.rs/chrono/0.4.45/chrono/
[serde-visitor]: https://docs.rs/serde/1.0.229/serde/de/trait.Visitor.html
[rfc9457]: https://www.rfc-editor.org/rfc/rfc9457.html
[loco-migrations]: https://docs.rs/crate/loco-rs/1.4.0/source/src/db/migrate.rs
[seaorm-select]: https://github.com/SeaQL/sea-orm/blob/2.0.4/src/query/helper.rs
[seaorm-active]: https://github.com/SeaQL/sea-orm/blob/2.0.4/src/entity/active_model.rs
[seaorm-relations]: https://github.com/SeaQL/sea-orm/blob/2.0.4/CHANGELOG.md
[seaorm-migration]: https://docs.rs/crate/sea-orm-migration/2.0.4/source/src/migrator.rs
[loco-db-config]: https://docs.rs/crate/loco-rs/1.4.0/source/src/config/database.rs
[loco-connect]: https://docs.rs/crate/loco-rs/1.4.0/source/src/db/connect.rs
[sqlx-pool]: https://github.com/transact-rs/sqlx/blob/v0.9.1/sqlx-core/src/pool/options.rs
[tokio-runtime]: https://docs.rs/tokio/1.54.1/tokio/runtime/struct.Builder.html#method.worker_threads
[loco-tenancy]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/how-to/multi-tenancy.md
[seaorm-tx]: https://docs.rs/sea-orm/2.0.4/sea_orm/trait.TransactionTrait.html
[postgres-like]: https://www.postgresql.org/docs/18/functions-matching.html#FUNCTIONS-LIKE
[postgres-aggregates]: https://www.postgresql.org/docs/18/functions-aggregate.html
[postgres-update]: https://www.postgresql.org/docs/18/sql-update.html
[postgres-time]: https://www.postgresql.org/docs/18/datatype-datetime.html
[postgres-zone]: https://www.postgresql.org/docs/18/functions-datetime.html#FUNCTIONS-DATETIME-ZONECONVERT
[postgres-isolation]: https://www.postgresql.org/docs/18/transaction-iso.html
[postgres-locks]: https://www.postgresql.org/docs/18/explicit-locking.html
[postgres-indexes]: https://www.postgresql.org/docs/18/indexes-expressional.html
[axum-extractor]: https://docs.rs/axum/0.8.9/axum/extract/trait.FromRequestParts.html
[getrandom]: https://docs.rs/getrandom/0.4.3/getrandom/fn.fill.html
[rfc4648]: https://www.rfc-editor.org/rfc/rfc4648.html#section-5
[bcrypt]: https://docs.rs/bcrypt/0.19.2/bcrypt/
[tokio-blocking]: https://docs.rs/tokio/1.54.1/tokio/task/fn.spawn_blocking.html
[cpu-topology]: https://www.kernel.org/doc/html/v6.12/admin-guide/cputopology.html
[loco-storage]: https://docs.rs/crate/loco-rs/1.4.0/source/src/config/storage.rs
[loco-aws]: https://docs.rs/crate/loco-rs/1.4.0/source/src/storage/drivers/aws.rs
[opendal-s3]: https://github.com/apache/opendal/blob/v0.58.2/core/services/s3/src/backend.rs
[loco-queue]: https://docs.rs/crate/loco-rs/1.4.0/source/src/bgworker/pg.rs
[loco-queue-config]: https://docs.rs/crate/loco-rs/1.4.0/source/src/config/queue.rs

[axum-multipart]: https://docs.rs/axum/0.8.9/axum/extract/struct.Multipart.html
[multer-field]: https://docs.rs/multer/3.1.0/multer/struct.Field.html
[multer-disposition]: https://docs.rs/crate/multer/3.1.0/source/src/constants.rs
[loco-opendal]: https://docs.rs/crate/loco-rs/1.4.0/source/src/storage/drivers/opendal_adapter.rs
[loco-worker]: https://docs.rs/loco-rs/1.4.0/loco_rs/bgworker/trait.BackgroundWorker.html
[loco-retry]: https://docs.rs/crate/loco-rs/1.4.0/source/src/bgworker/sql.rs
[postgres-timeout]: https://www.postgresql.org/docs/18/runtime-config-client.html#GUC-TRANSACTION-TIMEOUT
[seaorm-stream]: https://docs.rs/sea-orm/2.0.4/sea_orm/trait.StreamTrait.html
[csv-writer]: https://docs.rs/csv/1.4.0/csv/struct.WriterBuilder.html
[opendal-writer]: https://docs.rs/opendal/0.58.2/opendal/struct.Operator.html#method.writer_with
[opendal-reader]: https://docs.rs/opendal/0.58.2/opendal/struct.FuturesBytesStream.html#method.metadata
