# Go net/http source record

The stable entry uses the `net/http` standard library from Go 1.27.4 and an
independent Go module. Review is pending for the idiomatic-production profile
and all three allocations. The entry implements all 50 business operations.

## Registered tuning candidates

The web stage compares Go's affinity-aware default `GOMAXPROCS` with the
allocation's physical-core count (6, 2 or 6). This adjusts scheduler parallelism
in the single web process. The web and queue keep their existing per-process
`GOMEMLIMIT` soft targets within the shared application cgroup. The CPU mask and
hard memory cap are unchanged.
[Go 1.27.4 runtime settings](https://pkg.go.dev/runtime@go1.27.4#GOMAXPROCS)

The database stage varies pgxpool `MaxConns` with zero overflow. The worker
stage compares the one-job baseline with two and four concurrent jobs
through `QueueConfig.MaxWorkers`. Four workers raise River's theoretical
fetch ceiling to about 40 job starts per second at the default 100 ms
cooldown. The six-connection worker pool covers four jobs, fetching and
one spare connection. River takes its LISTEN connection out of the pool
with pgx's `Hijack`, so count it separately alongside the one-connection
inspector. The largest totals are 24 + 6 + 1 + 1 = 32 at baseline and
memory-scaling and 16 + 6 + 1 + 1 = 24 at core-scaling, within the
32-session runtime role cap.
[pgxpool 5.13.0 pool configuration](https://github.com/jackc/pgx/blob/v5.13.0/pgxpool/pool.go) ·
[River 0.51.2 queue configuration](https://pkg.go.dev/github.com/riverqueue/river@v0.51.2#QueueConfig) ·
[River 0.51.2 fetch batch size](https://github.com/riverqueue/river/blob/v0.51.2/producer.go#L1047-L1049) ·
[River pgx listener](https://github.com/riverqueue/river/blob/v0.51.2/riverdriver/riverpgxv5/river_pgx_v5_driver.go#L1179-L1217)

## Build and serving

| Choice | Evidence and reason |
| --- | --- |
| Go 1.27.4 on Linux amd64 | The Go project published 1.27.4 as a maintenance release. The manifest pins the source release and the Linux amd64 manifests of the official Go trixie builder and Distroless static Debian 13 runtime. The builder checks the installed Go release. `CGO_ENABLED=0` builds a static executable. The runtime runs it as UID/GID 65532. [Go release](https://go.dev/doc/devel/release#go1.27.4), [Go image source](https://github.com/docker-library/golang/blob/6aa5c5f09346fb65fdefa941a23eb3cb25ba7b1a/1.27/trixie/Dockerfile), [Distroless static Debian 13](https://github.com/GoogleContainerTools/distroless#what-images-are-available) |
| Offline build | The staging script fetches Go module proxy artifacts from the committed dependency lock. The offline builder resolves with that proxy alone and verifies the module checksums using `go.sum`. It rejects any change to the sums. The sqlc 1.31.1 release archive, canonical schema input and IANA 2026f inventory are SHA-256-pinned in [artifacts.toml](artifacts.toml). The build regenerates sqlc output and compares it with the committed files. `-pgo=off` disables Go's automatic `default.pgo` lookup. The entry uses the stock linker, compiler and allocator with `-trimpath` for reproducibility. [Go command](https://pkg.go.dev/cmd/go@go1.27.4), [Go module authentication](https://go.dev/ref/mod#authenticating), [sqlc 1.31.1 release](https://github.com/sqlc-dev/sqlc/releases/tag/v1.31.1) |
| HTTP lifecycle | A method-aware `ServeMux` serves HTTP on the platform's loopback address. Go's accepted TCP connections have `TCP_NODELAY` enabled by default. nginx supplies the access log and request ID. Go sends synchronous JSON operational logs to stderr at info and above, omitting raw request data, panic values and driver messages. No framework-specific reverse proxy or supervisor is required. [ServeMux and Server](https://pkg.go.dev/net/http@go1.27.4), [TCP implementation](https://github.com/golang/go/blob/go1.27.4/src/net/tcpsock.go), [slog JSON handler](https://pkg.go.dev/log/slog@go1.27.4#NewJSONHandler) |
| Timeouts and readiness | The upstream server sets a 5 s header, 10 s read, 10 s write and 60 s idle timeout, plus a 32 KiB header limit. nginx supplies shared client, buffering and upstream limits. The server stops accepting connections on SIGTERM and waits up to 20 s for active requests before closing connections. Liveness is a process probe. Readiness uses a 1 s pgx pool ping, returning the common 503 when PostgreSQL is unreachable. [http.Server](https://pkg.go.dev/net/http@go1.27.4#Server), [signals](https://pkg.go.dev/os/signal@go1.27.4#NotifyContext), [pgx pool](https://pkg.go.dev/github.com/jackc/pgx/v5@v5.13.0/pgxpool#Pool.Ping) |
| Runtime and pool budgets | At baseline Go chooses `GOMAXPROCS` from affinity and records the effective value. Set `GOMEMLIMIT` to 3072 MiB with a 4 GiB cap and 768 MiB with a 1 GiB cap to leave space for nginx and memory outside Go's soft limit. Use one web process. Maximum web pool connections are 12 at baseline and under memory scaling, and 8 under core scaling. Registered candidates are in the manifest, with a database role ceiling of 32. The worker adds a six-connection pool and a separate River listener. Queue inspection can use one more connection. The largest candidate therefore uses at most 32 connections. The worker has a separate 128 MiB Go runtime memory target within the allocation. The pool has no overflow and starts with zero idle or warm connections. Keep pgx's liveness check for connections idle over one second, one-hour lifetime with five-minute jitter, 30-minute idle lifetime and one-minute pool maintenance. Set the dial timeout to two seconds. [Go runtime](https://pkg.go.dev/runtime@go1.27.4), [pgx pool settings](https://github.com/jackc/pgx/blob/v5.13.0/pgxpool/pool.go) |

## Canonical persistence and API gap fillers

- **SQL and bookkeeping.** sqlc 1.31.1 generates pgx 5.13.0 queries and types
  from canonical DDL. PostgreSQL identity IDs map to `int64` and are rendered
  as decimal strings. Nullable IDs use pointers and required timestamps use
  `time.Time` on explicit UTC connections. Queries include organisation IDs
  in directory lookups, joins and mutations. Goose 3.30.2 runs separately
  with the preparation credential. The `EnsureDBVersionContext` entry point initializes only its version-0
  ledger. Its table and identity
  sequence are declared migration bookkeeping. The River migration state
  lives in the dedicated queue schema. Web startup uses the platform's
  unprivileged runtime credential, and has no migrations or seed step.
  [sqlc pgx guide](https://docs.sqlc.dev/en/v1.31.1/guides/using-go-and-pgx.html),
  [sqlc type overrides](https://docs.sqlc.dev/en/v1.31.1/howto/overrides.html),
  [Goose bookkeeping](https://pkg.go.dev/github.com/pressly/goose/v3@v3.30.2#EnsureDBVersionContext),
  [Goose ledger DDL](https://github.com/pressly/goose/blob/v3.30.2/internal/dialects/postgres.go)
- **Authentication.** `crypto/rand` issues 32 bytes, `base64.RawURLEncoding`
  encodes them and `crypto/sha256` supplies the lowercase hex digest for
  storage. Verify the canonical bearer spelling, reload the token on each
  request and delete only that token on logout. pgx supplies the current
  grants on each organisation request. No auth cache or last-used writes.
  For a well-formed unknown email, verify against a process-local dummy
  hash at the same cost. Bcrypt runs in request goroutines with a
  cancellation-aware limit of one operation per allocated physical core
  (6/2/6). `x/crypto` v0.58.0 is required by validator 10.30.6. The released
  bcrypt code emits `2a` and uses the same algorithm for `2b`. The adapter
  writes those computed bytes under the `2b` prefix after the contract's
  UTF-8, NUL and 72-byte checks, and compares seeded `2b` hashes directly.
  The contract omits throttling, invitation emails and email verification.
  [crypto/rand](https://pkg.go.dev/crypto/rand@go1.27.4),
  [base64](https://pkg.go.dev/encoding/base64@go1.27.4#RawURLEncoding),
  [sha256](https://pkg.go.dev/crypto/sha256@go1.27.4),
  [bcrypt implementation](https://github.com/golang/crypto/blob/v0.58.0/bcrypt/bcrypt.go),
  [validator module requirements](https://github.com/go-playground/validator/blob/v10.30.6/go.mod)
- **Validation and time.** Go's JSON syntax decoder rejects duplicate keys,
  invalid UTF-8 and lone surrogates before field validation. Validator
  10.30.6 enforces normalized text length. The HTTP layer fills the contract's
  gaps for null and missing fields, ASCII email normalization, JSON Pointers,
  exact field codes, strict query integers and normative time-zone
  membership. Responses use explicit wire structures and UTC milliseconds.
  The business observation clock is separate from token expiry and command
  timestamps. [jsontext](https://pkg.go.dev/encoding/json/jsontext@go1.27.4),
  [validator built-in rules](https://github.com/go-playground/validator/blob/v10.30.6/doc.go),
  [time](https://pkg.go.dev/time@go1.27.4)
- **Consistency.** Directory reads use read-only repeatable-read transactions
  for grants, rows and totals. Directory commands take `FOR UPDATE` on the organisation row
  and refresh actor grants after waiting. Invitation creation and
  registration take a transaction advisory lock keyed by normalised email
  before any organisation locks. When multiple organisations are involved
  they are locked by ascending numeric ID. Membership changes also lock the
  target row so later work assignment can share that guard. Compare versions
  and check the last Administrator under the organisation lock. Activity
  records and effective business changes commit together. A membership
  command determines response visibility from the changed state in that
  transaction before sending the response after commit.
  [PostgreSQL 18 locking](https://www.postgresql.org/docs/18/explicit-locking.html),
  [PostgreSQL 18 isolation](https://www.postgresql.org/docs/18/transaction-iso.html),
  [pgx transactions](https://pkg.go.dev/github.com/jackc/pgx/v5@v5.13.0#BeginTxFunc)

## Customers, projects, work orders and tasks

- **Scoped reads.** The existing ServeMux and pgx transaction wrapper keep
  grant lookup, visibility, totals, pages, shallow references and roll-ups
  in one read-only repeatable-read snapshot. sqlc binds optional filters and
  embeds the canonical rows in typed projections. PostgreSQL applies
  organisation and work visibility before counting or paging. Restricted reads
  select owned and assigned order IDs through the canonical indexes and
  avoid rerunning the assignment lookup for each candidate order (#186). Customer name
  and work order title search use the canonical ASCII-folded expressions
  with escaped LIKE patterns and the existing trigram indexes. A work
  order search can also use its numeric number.
  [Go ServeMux](https://pkg.go.dev/net/http@go1.27.4#ServeMux),
  [sqlc macros](https://docs.sqlc.dev/en/v1.31.1/reference/macros.html),
  [PostgreSQL 18 snapshots](https://www.postgresql.org/docs/18/transaction-iso.html#XACT-REPEATABLE-READ),
  [PostgreSQL 18 LIKE](https://www.postgresql.org/docs/18/functions-matching.html#FUNCTIONS-LIKE),
  [PostgreSQL 18 pg_trgm](https://www.postgresql.org/docs/18/pgtrgm.html)
- **Values and dates.** Task values use integer arithmetic. PostgreSQL rolls
  up those values with exact numeric sums and filtered counts. The full
  project budget guard runs independently of the caller's work visibility.
  pgx preserves nullable calendar dates and microsecond schedule instants.
  Go's time package loads the organisation's current time zone from the
  pinned runtime image, which ships Debian tzdata 2026f-0+deb13u1. A work
  order response computes its local date once from the business observation
  clock. Command timestamps use the ordinary UTC clock.
  [PostgreSQL 18 aggregate types](https://www.postgresql.org/docs/18/functions-aggregate.html),
  [pgx date and timestamp codecs](https://pkg.go.dev/github.com/jackc/pgx/v5@v5.13.0/pgtype),
  [Go time locations](https://pkg.go.dev/time@go1.27.4#LoadLocation),
  [Debian tzdata 2026f-0+deb13u1](https://sources.debian.org/src/tzdata/2026f-0%2Bdeb13u1/)
- **Commands.** Work commands refresh permissions under `FOR SHARE`
  on the organisation row. Customer and project row locks protect archives
  and versions. Work order locks protect task positions, versions and
  cascades. Budget changes lock the project before checking committed value,
  and assignment changes lock affected memberships in ascending ID order.
  Schedules use half-open comparisons with full stored precision.
  Work order numbering updates the organisation's counter with
  `UPDATE … RETURNING` in the same transaction as creation. Versions,
  cascades and activity records commit in that transaction. Task deletion
  also removes comment and attachment metadata while recording ancestry
  and withholding comment text. It queues the deleted attachments’ object
  keys in the same transaction.
  [PostgreSQL 18 row locking](https://www.postgresql.org/docs/18/explicit-locking.html#LOCKING-ROWS),
  [PostgreSQL 18 UPDATE](https://www.postgresql.org/docs/18/sql-update.html),
  [PostgreSQL 18 DELETE](https://www.postgresql.org/docs/18/sql-delete.html),
  [pgx transaction helper](https://pkg.go.dev/github.com/jackc/pgx/v5@v5.13.0#BeginTxFunc)

## Comments, attachments, activity and dashboard

- Comment and attachment lists resolve the visible parent before paging.
  Activity filters preserve the surviving work order for deleted tasks
  and their children, and restrict report activity to an eligible requester.
  The sqlc query uses record types for full work visibility and lets
  PostgreSQL plan the exact total and ordered page separately.
  The dashboard uses a repeatable-read snapshot and one business-clock
  observation. PostgreSQL filters by current visibility before computing
  totals. [PostgreSQL 18 transaction isolation](https://www.postgresql.org/docs/18/transaction-iso.html)
- Uploads use `net/http.Request.ParseMultipartForm` and
  `mime/multipart.FileHeader.Open`. The 10,065,536-byte envelope matches the
  ingress bound. Files exceeding the 256 KiB multipart memory threshold
  spool to disk. The parser retains repeated named values and files, so
  the entry rejects them and unexpected named parts with 422. Go may
  ignore unnamed parts. Go's `Part.FileName` applies Linux
  `filepath.Base`, stripping slash-delimited directories. A delivered
  filename containing a backslash or otherwise failing the contract's
  basename rules is rejected. Go delivers the full file-part Content-Type
  in `FileHeader.Header`. The entry enforces the allowed types, parameters
  and signatures, and stores a canonical type. The standard API drops
  text-part headers, so declared text-part media types and charsets are
  ignored and the text values must be UTF-8. No parser extension is used.
  [Go multipart API](https://pkg.go.dev/mime/multipart@go1.27.4),
  [Go form parser](https://pkg.go.dev/net/http@go1.27.4#Request.ParseMultipartForm)
- The AWS SDK for Go v2 S3 client uses the supplied endpoint and region,
  explicit path-style addressing, static runtime credentials and SDK
  checksum and retry defaults. Uploads use known-length seekable streams
  and a generated object key. The web process stores the bytes outside the
  database transaction, then rechecks membership, parent visibility and
  lifecycle under the shared organisation lock and the work order or
  project lock before committing metadata. Comment and attachment mutations
  use the same parent locks.
  Downloads stream through Go using the stored type and contract
  Content-Disposition. The application checks S3's length against
  attachment metadata before sending headers. Unused objects can remain
  if an upload's metadata transaction fails or a report attempt is lost
  after S3 accepted its bytes. There is no automated orphan cleanup.
  [AWS SDK S3](https://pkg.go.dev/github.com/aws/aws-sdk-go-v2/service/s3@v1.117.1),
  [S3 prototype](https://github.com/TLB-Labs/web-benchmark/tree/task/s3-clients/task-s3-clients/go)

## Background jobs and reports

- River 0.51.2 runs one foreground worker process and one concurrent job on
  the default queue at baseline. The web process inserts jobs
  into the command transaction with `InsertTx`. River counts started
  attempts, including lost reservations. The default job timeout and
  rescue age are both 125 seconds, with a two-second retry delay, a
  three-attempt limit and a 25-second soft stop. The River worker takes
  no new jobs after SIGTERM, and the platform retains its 30-second
  process group deadline. Discarded jobs are retained indefinitely for
  durable failure accounting. The worker publishes its ready marker via
  an atomic rename after starting River. Both PostgreSQL and S3 clients
  use the supplied endpoints in replacement workers.
  [River client](https://pkg.go.dev/github.com/riverqueue/river@v0.51.2),
  [queue prototype](https://github.com/TLB-Labs/web-benchmark/tree/prototype/queue-recovery/prototype-queue-recovery/river)
- Commands determine active notification recipients and capture event
  snapshots under the shared organisation lock. Mark-read updates only the
  caller’s unread rows. A worker commits all rows for a
  command with `JobCompleteTx`. Its transaction has a 120-second budget.
  File deletion retries use the same key and S3's idempotent delete.
  The preparation role invokes River's own migrator in `wb_queue`.
  The dedicated bookkeeping schema accommodates River's enum and SQL
  function, which table and sequence exclusions cannot represent. The
  platform checks the declared schema, extension inventory and bookkeeping
  relations. The restore fingerprint includes the queue schema's auxiliary
  types and routines. The worker role receives DML and usage grants only.
  [River transactional completion](https://pkg.go.dev/github.com/riverqueue/river@v0.51.2#JobCompleteTx),
  [River migrations](https://pkg.go.dev/github.com/riverqueue/river@v0.51.2/rivermigrate)
- Report requests lock the requester’s membership before checking the
  idempotency key and capture the time zone on first acceptance. Generation reads current eligibility and
  work visibility in one repeatable-read snapshot. A sqlc keyset query
  bounds each batch of result rows, and CSV is written to a temporary
  file so the SDK can send a known-length object. The local date comes
  from PostgreSQL's time zone conversion. The application writes CSV
  quoting explicitly because `encoding/csv.Writer` quotes leading
  whitespace and alters embedded newlines when configured for CRLF.
  [Go CSV writer](https://github.com/golang/go/blob/go1.27.4/src/encoding/csv/writer.go),
  [PostgreSQL time zone conversion](https://www.postgresql.org/docs/18/functions-datetime.html#FUNCTIONS-DATETIME-ZONECONVERT)
- A report attempt has a 120-second context deadline and increments the
  canonical attempt number from River's reservation. PostgreSQL also
  bounds the publication transaction. Only the current attempt can
  publish its fresh object key. Terminal state, the eligible active
  requester's notification and River completion commit together.
  A rescuer can discard a lost third reservation without invoking the
  worker. A one-second reconciliation loop reads River's durable
  discarded rows and finishes the corresponding reports and their
  notifications atomically. Queue inspection counts unfinished
  discarded reports as pending work until this reconciliation commits.
  This integration reads the pinned River job table because worker error
  hooks don't observe lost reservations. A terminal report failure can
  briefly lag the queue discard.
  [River rescuer](https://github.com/riverqueue/river/blob/v0.51.2/internal/maintenance/job_rescuer.go),
  [PostgreSQL transaction timeout](https://www.postgresql.org/docs/18/runtime-config-client.html#GUC-TRANSACTION-TIMEOUT)

## Activity pagination

- The sqlc activity query sums exact counts across disjoint visibility branches and selects ordered page IDs independently. The second query joins actors for that page in the same snapshot. [Canonical index overlay](../../../../schema/index-overlays/v2.json)
