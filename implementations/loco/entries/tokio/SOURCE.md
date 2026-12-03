# Loco 1.4.0 on Tokio

The `loco/tokio` entry uses the published stable `loco-rs` 1.4.0 crate. The crate's VCS record identifies commit `34fe822243e8dff5420ac1afdde893e165e99b64`. The manifest records the release SHA-256, the Linux amd64 image manifest digests, the contract pin and the committed Cargo lock. Every registry archive and the contract time-zone inventory are checked against the artifact lock before the network-disabled image build. The builder verifies the archives again before installing the local Cargo directory source. Only the release binary and production configuration go into the Debian 13 distroless image as UID and GID 65532. [Published Loco crate][loco-crate] · [Loco Docker template][docker-template] · [Cargo source replacement][cargo-sources] · [Official Rust images][rust-image] · [Distroless Debian 13 images][distroless]

## HTTP and configuration

- The REST template's `Hooks`, `AppContext`, `AppRoutes` and production YAML configure and boot the implementation. Controllers are ordinary Axum handlers on Loco's router. The serve hook binds the platform's loopback address, enables `TCP_NODELAY` through Axum's listener extension and uses Loco's shutdown signal and hook. Shared nginx sets the external HTTP limits, keep-alive and timeouts. No on-shutdown hook closes the pool before in-flight requests drain. [Loco REST template][app-template] · [Loco production template][production-template] · [Loco boot][loco-boot] · [Loco Hooks][loco-hooks] · [Axum listener extension][axum-listener] · [nginx configuration](../../../../platform/src/wb/runtime/nginx/)
- Production uses synchronous operational JSON logging at info and above. The request span accepts the ingress request ID. The platform records HTTP access at nginx. Loco access logging, SQL logging, ETag processing and compression are disabled. A **10,065,536-byte** limit replaces Loco's default 2 MB payload limit and matches the ingress envelope. The JSON decoder applies the same byte cap to its bounded input. The live route checks process health and the ready route gives PostgreSQL a 750 ms connection-and-ping budget. [Loco middleware][loco-middleware] · [Loco payload limit][loco-limit] · [Loco logging][loco-logging]
- The contract's strict wire decoder rejects duplicate keys at every depth. It performs normalization, shape checks and error ordering before mapping failures to RFC 9457. Loco's `ValidatorTrait` wraps the pinned validator crate for scalar lengths. The application owns the contract's term-specific wire checks, permission precedence and 422 response mapping because the stock Loco validation extractor returns 400. The checked time-zone inventory comes from the contract. The business clock adapter loads the platform observation instant separately from wall-clock command and authentication timestamps. [Loco validation adapter][loco-validation] · [Loco validation extractor][loco-validator] · [Serde visitor][serde-visitor] · [RFC 9457][rfc9457] · [Contract rules](../../../../contract/behaviour.md)

## PostgreSQL and organisation isolation

- SeaORM 2.0.4 uses SQLx 0.9.1 and the canonical PostgreSQL initialisation. The entities use bigint identities, offset-aware timestamps and composite organisation-owned relations for membership roles, role grants and activity actors. SeaORM schema sync and Loco boot migrations, truncation and recreation are disabled. The platform's preparation command runs the Loco migrator and excludes only its `public.seaql_migrations` ledger from schema comparison. The ledger needs no sequence. [Loco migrations][loco-migrations] · [SeaORM composite relations][seaorm-relations] · [SeaORM migrations][seaorm-migration] · [Canonical schema](../../../../schema/README.md)
- The web pool uses a one-connection minimum, a baseline maximum of 12, 2 seconds to acquire a connection and a 600-second idle timeout. These replace the template's 500 ms durations. The max connection and Tokio thread sweeps are declared in the manifest. The platform supplies the database URL and credentials directly to the process. [Loco database configuration][loco-db-config] · [Loco connection setup][loco-connect] · [SQLx pool options][sqlx-pool] · [Tokio runtime configuration][tokio-runtime]
- Active membership and grants are read from PostgreSQL for each authorised request. SeaORM scopes organisation-owned lookups and joins. Lists count, page and read grants in one read-only repeatable-read transaction, with a bounded batch query for grants and SQL ordering by timestamp and ASCII decimal ID. The implementation owns this policy because Loco's organisation scoping helpers do not automatically scope joins or implement grant delegation. [Loco multi-tenancy guide][loco-tenancy] · [SeaORM transactions][seaorm-tx] · [PostgreSQL isolation][postgres-isolation]
- Directory commands hold an exclusive lock on the organisation row, then refresh membership and grants, resolve paths and references, compare versions and apply guards. Registration and membership creation take an email transaction advisory lock before any organisation lock. Activation locks multiple organisations in numeric ID order and refreshes pending memberships under those locks. The expression-index lookup, advisory lock and unfinished work predicate are PostgreSQL-specific queries through SeaORM. Activity records commit in the same transaction with a single command timestamp and only changed public values. [PostgreSQL locking][postgres-locks] · [PostgreSQL expression indexes][postgres-indexes] · [Contract rules](../../../../contract/behaviour.md)

## Sessions, storage and queue

- The custom Axum request-parts extractor on Loco's context reads the opaque token repository on every protected request. Tokens use 32 operating-system random bytes, canonical unpadded base64url, SHA-256 of the encoded bearer, and a 24-hour wall-clock expiry. A failed unknown-email sign-in runs the same cost-12 verification as an existing user. The shared bcrypt pin produces portable `$2b$` hashes. Tokio runs hashing and verification on its blocking pool behind a semaphore sized by Linux CPU affinity and physical-core sibling lists. The blocking closure holds its permit through completion. [Axum extractor][axum-extractor] · [getrandom][getrandom] · [RFC 4648][rfc4648] · [bcrypt crate][bcrypt] · [Tokio blocking tasks][tokio-blocking] · [Linux CPU topology][cpu-topology]
- Loco's AWS storage driver uses OpenDAL 0.58.2 with runtime-supplied endpoint, region, bucket and credentials. OpenDAL's S3 driver defaults to path-style addressing and standard checksums. This slice configures the storage provider. Attachment and Report transfer operations are outside its compliance scope. [Loco storage configuration][loco-storage] · [Loco AWS driver][loco-aws] · [OpenDAL S3][opendal-s3]
- This build phase declares `queue: null` and starts no worker. Loco defaults to `BackgroundQueue` and refuses to boot without a configured backend in that mode. With no job handlers in this slice, the configuration uses `ForegroundBlocking` until the jobs ticket enables the backend. The jobs ticket introduces the separate Loco PostgreSQL worker and queue bookkeeping. The fixed design uses one-second polling, two retries, minute-old reaping at five-second intervals, and a durable application attempt guard because retry policy alone does not bound starts after a hard kill. The Loco queue API inserts after commit through its own pool, leaving a commit-to-enqueue gap unless the jobs ticket adds a durability mechanism. [Loco PostgreSQL queue][loco-queue] · [Loco worker options][loco-queue-config] · [Queue recovery decision](https://github.com/TLB-Labs/web-benchmark/issues/29)

Review and tuning are pending. The [build-phase scope](compliance-scope.txt) records the implemented operations for Small smoke runs.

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
[loco-middleware]: https://docs.rs/crate/loco-rs/1.4.0/source/src/controller/middleware/mod.rs
[loco-limit]: https://docs.rs/crate/loco-rs/1.4.0/source/src/controller/middleware/limit_payload.rs
[loco-logging]: https://docs.rs/crate/loco-rs/1.4.0/source/src/logger.rs
[loco-validation]: https://docs.rs/crate/loco-rs/1.4.0/source/src/validation.rs
[loco-validator]: https://docs.rs/crate/loco-rs/1.4.0/source/src/controller/extractor/validate.rs
[serde-visitor]: https://docs.rs/serde/1.0.229/serde/de/trait.Visitor.html
[rfc9457]: https://www.rfc-editor.org/rfc/rfc9457.html
[loco-migrations]: https://docs.rs/crate/loco-rs/1.4.0/source/src/db/migrate.rs
[seaorm-relations]: https://github.com/SeaQL/sea-orm/blob/2.0.4/CHANGELOG.md
[seaorm-migration]: https://docs.rs/crate/sea-orm-migration/2.0.4/source/src/migrator.rs
[loco-db-config]: https://docs.rs/crate/loco-rs/1.4.0/source/src/config/database.rs
[loco-connect]: https://docs.rs/crate/loco-rs/1.4.0/source/src/db/connect.rs
[sqlx-pool]: https://github.com/transact-rs/sqlx/blob/v0.9.1/sqlx-core/src/pool/options.rs
[tokio-runtime]: https://docs.rs/tokio/1.54.1/tokio/runtime/struct.Builder.html#method.worker_threads
[loco-tenancy]: https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/website/src/content/docs/docs/how-to/multi-tenancy.md
[seaorm-tx]: https://docs.rs/sea-orm/2.0.4/sea_orm/trait.TransactionTrait.html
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
