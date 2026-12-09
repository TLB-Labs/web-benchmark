# Gin source record

Gin **1.12.0** is a published stable release. The GitHub release metadata
sets `prerelease: false`. The manifest pins the Go module proxy ZIP and the
Go checksum lock pins the unpacked module and its metadata. The entry covers
all 50 operations of contract 1.2.0.
Independent agent review is pending for Idiomatic production and all three
allocations. [Gin release](https://github.com/gin-gonic/gin/releases/tag/v1.12.0),
[release metadata](https://api.github.com/repos/gin-gonic/gin/releases/tags/v1.12.0)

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

- The Linux amd64 builder uses the official Go 1.27.4 trixie image. The
  static executable runs as UID/GID 65532 in Distroless static Debian 13. The
  Dockerfile checks the toolchain version and builds with `CGO_ENABLED=0`,
  `-trimpath` and `-pgo=off`. The last flag disables automatic
  `default.pgo` lookup. The compiler, linker and allocator use stock settings.
  The image pins and build flags follow the Go net/http entry's platform
  integration. Gin owns its production packages and SQL.
  [Go release](https://go.dev/doc/devel/release#go1.27.4),
  [Go build flags](https://pkg.go.dev/cmd/go@go1.27.4),
  [Go image](https://github.com/docker-library/golang/blob/6aa5c5f09346fb65fdefa941a23eb3cb25ba7b1a/1.27/trixie/Dockerfile),
  [Distroless static Debian 13](https://github.com/GoogleContainerTools/distroless#what-images-are-available),
  [Go net/http entry](../../../go/entries/net-http/SOURCE.md)
- The staging script sets up a file-backed Go module proxy and SHA-256
  verifies the Gin release, the security upgrades, the River and S3 pins,
  sqlc 1.31.1, the
  canonical schema input and the IANA 2026f zone inventory. The network-free
  build verifies module contents against `go.sum`, compares regenerated
  sqlc files with the committed output and verifies the sum file stays fixed.
  [Go module authentication](https://go.dev/ref/mod#authenticating),
  [sqlc 1.31.1 release](https://github.com/sqlc-dev/sqlc/releases/tag/v1.31.1),
  [Pinned artifacts](artifacts.toml)
- Gin uses `gin.New` in release mode, route groups, per-request middleware
  and the configured `http.Server` as its handler. The only trusted proxy is
  the platform's IPv4 loopback nginx hop. Forwarded client IP handling is off.
  The entry listens on loopback and nginx is its sole workload ingress.
  Gin's HTTP/2 cleartext switch stays off. Go uses `TCP_NODELAY` on accepted
  TCP sockets. The shared nginx transport supplies access logs and the request
  ID. The entry uses synchronous slog JSON at info and above, with a recovery
  handler that omits requests, panic values and driver messages. Only the
  route template, nginx request ID and SQLSTATE are included in request
  failure diagnostics.
  [Gin router and proxy settings](https://github.com/gin-gonic/gin/blob/v1.12.0/gin.go),
  [Gin release mode](https://github.com/gin-gonic/gin/blob/v1.12.0/mode.go),
  [Go TCP implementation](https://github.com/golang/go/blob/go1.27.4/src/net/tcpsock.go),
  [slog JSON handler](https://pkg.go.dev/log/slog@go1.27.4#NewJSONHandler)
- The server has 5 s header, 10 s read and write, and 60 s idle timeouts,
  with a 32 KiB header setting. These are engineering choices shared with
  the existing Go entry. nginx supplies its own shorter upstream deadlines.
  SIGTERM stops intake and gives active requests up to 20 s to finish,
  then closes connections. Liveness answers 204. Readiness pings PostgreSQL
  with a 1 s timeout and returns 503 when unavailable. The platform starts
  RustFS for Small preparation and verifies it independently. Attachment
  and report file delivery depend on RustFS.
  [Go server](https://pkg.go.dev/net/http@go1.27.4#Server),
  [Signal handling](https://pkg.go.dev/os/signal@go1.27.4#NotifyContext),
  [pgx readiness](https://pkg.go.dev/github.com/jackc/pgx/v5@v5.13.0/pgxpool#Pool.Ping)
- One web process leaves `GOMAXPROCS` to Go's affinity-aware runtime and
  logs the effective value. `GOMEMLIMIT` starts at 3072 MiB under a 4 GiB
  cap and 768 MiB under a 1 GiB cap, alongside a worker with a 128 MiB
  target. These are soft limits and share the allocation with nginx.
  Baseline and memory-scaling start at 12 web pgx connections and
  core-scaling at 8. The worker has a six-connection pool and a separate
  River listener. The inspector allows one connection. Together with the
  largest web pool candidate of 24, they reach the PostgreSQL role ceiling
  of 32. Bookkeeping
  uses one privileged Goose connection and a separate one-connection
  River pool during preparation. Runtime pools start empty with no
  overflow, uses a 2 s connection timeout and retains pgx's acquire ping
  policy, one-hour connection lifetime with five-minute jitter, 30-minute
  idle lifetime and one-minute maintenance.
  [Go runtime variables](https://pkg.go.dev/runtime@go1.27.4),
  [pgx pool implementation](https://github.com/jackc/pgx/blob/v5.13.0/pgxpool/pool.go)

## Canonical persistence and wire rules

- sqlc 1.31.1 uses the canonical DDL to generate the entry's pgx 5.13.0
  bindings. PostgreSQL `bigint` IDs map to `int64`, nullable IDs to
  pointers, and non-null `timestamptz(6)` to `time.Time` on UTC connections.
  The wire layer renders decimal IDs and UTC timestamps truncated to
  milliseconds. Organisation-owned lookups, joins and writes carry the
  organisation ID, backed by canonical composite foreign keys. The
  platform applies the schema. Goose 3.30.2 initialises its version-zero
  ledger under the preparation credential. The manifest excludes its ledger,
  its identity sequence and the declared River bookkeeping objects. The runtime receives the unprivileged
  application credential from `WB_DATABASE_URL` and starts without DDL or
  seeding. The platform injects separate bookkeeping and runtime credentials
  through the same binding.
  [sqlc pgx guide](https://docs.sqlc.dev/en/v1.31.1/guides/using-go-and-pgx.html),
  [sqlc type overrides](https://docs.sqlc.dev/en/v1.31.1/howto/overrides.html),
  [Goose bookkeeping](https://pkg.go.dev/github.com/pressly/goose/v3@v3.30.2#EnsureDBVersionContext),
  [Goose PostgreSQL ledger](https://github.com/pressly/goose/blob/v3.30.2/internal/dialects/postgres.go)
- Gin authentication middleware runs before path, query and body validation.
  An entry-owned session repository generates 32 random bytes with
  `crypto/rand`, encodes them as unpadded base64url and stores the lowercase
  SHA-256 digest of the encoded token. Each request looks up the active digest.
  Expiry is 24 hours and logout deletes just the presented token. No token
  last-used writes or auth caches are used. Password work shares a
  cancellation-aware gate with one slot per allocated physical core
  (6/2/6). Unknown users take cost-12 dummy verification. The updated bcrypt
  library emits `$2a$` and supports the corrected computation for valid
  UTF-8 input at up to 72 bytes. The entry stores the resulting portable
  `$2b$` form and accepts the seeded `$2b$12$` hashes as supplied. The
  contract omits login throttling, invitation email and email verification.
  [Gin middleware dispatch](https://github.com/gin-gonic/gin/blob/v1.12.0/context.go),
  [crypto/rand](https://pkg.go.dev/crypto/rand@go1.27.4),
  [base64url](https://pkg.go.dev/encoding/base64@go1.27.4#RawURLEncoding),
  [SHA-256](https://pkg.go.dev/crypto/sha256@go1.27.4),
  [bcrypt implementation](https://github.com/golang/crypto/blob/v0.59.0/bcrypt/bcrypt.go)
- `ShouldBindWith` uses a custom Gin JSON binding to check the complete
  encoded value for duplicate keys, malformed UTF-8 and invalid Unicode
  scalars. The built-in Gin validator uses validator 10.30.6 for normalised
  text bounds. The binder adds field typing, omitted and null distinction,
  ASCII email rules, grant ordering, exact error pointers and strict
  query and path parameters. Gin renders JSON and RFC 9457 problems.
  Time zones must appear in the staged normative inventory. The business
  observation clock is separate from expiry and command timestamps.
  [Gin binding interface](https://github.com/gin-gonic/gin/blob/v1.12.0/binding/binding.go),
  [Gin validator](https://github.com/gin-gonic/gin/blob/v1.12.0/binding/default_validator.go),
  [Validator 10.30.6](https://github.com/go-playground/validator/blob/v10.30.6/doc.go),
  [Go JSON syntax](https://pkg.go.dev/encoding/json/jsontext@go1.27.4)
- A read-only repeatable-read transaction covers active membership,
  current grants, rows and totals on organisation list routes. The
  signed-in user's own membership page uses the same snapshot policy.
  Directory commands take `FOR UPDATE` on the organisation row and reload
  grants under that lock. Invitation creation and registration take the normalised-email
  transaction advisory lock before organisation rows. Registration
  acquires multiple organisation locks in ascending ID order. Membership
  edits share a membership row lock with assignment commands.
  The organisation lock guards last-Administrator transitions and role
  changes. Public activity changes, version advances and the mutation
  commit together. The response is emitted after commit, with visibility
  and the membership email projection taken from the command's changed
  state. Identical effective patches keep their versions and timestamps.
  [PostgreSQL 18 isolation](https://www.postgresql.org/docs/18/transaction-iso.html),
  [PostgreSQL 18 locks](https://www.postgresql.org/docs/18/explicit-locking.html),
  [pgx transaction helper](https://pkg.go.dev/github.com/jackc/pgx/v5@v5.13.0#BeginTxFunc)

## Customers, projects, work orders and tasks

- Gin route groups extend the authenticated organisation router. Reads
  use the existing read-only repeatable-read transaction for grants, target
  visibility, counts, pages, previews and roll-ups. The work bindings reuse
  strict JSON parsing and field validation. A transition checks the permission
  selected by a declared action before validating the media type and other
  fields, using the same bounded JSON read for both steps.
  [Gin 1.12.0 route groups](https://github.com/gin-gonic/gin/blob/v1.12.0/routergroup.go),
  [Gin 1.12.0 binding](https://github.com/gin-gonic/gin/blob/v1.12.0/binding/binding.go),
  [Go 1.27.4 JSON syntax](https://pkg.go.dev/encoding/json/jsontext@go1.27.4),
  [PostgreSQL 18 repeatable read](https://www.postgresql.org/docs/18/transaction-iso.html#XACT-REPEATABLE-READ)
- Entry-owned sqlc queries apply visibility before counting and paging, and
  project typed rows from the canonical schema. Restricted reads select owned
  and assigned order IDs through the canonical indexes and avoid rerunning
  the assignment lookup for each candidate order (#186). Customer name and work order
  title searches use the canonical ASCII-folded expressions and escape LIKE
  metacharacters. A work order search can also match its number exactly.
  Task values use exact integer arithmetic and PostgreSQL sums and filtered
  counts supply the roll-ups. Budget guards use all committed value in the
  project. pgx supplies calendar date and timestamp codecs. Schedules compare
  full stored precision with half-open intervals. The business observation
  clock supplies one date in the organisation's time zone per work order
  response. Command timestamps use the ordinary UTC clock.
  [sqlc 1.31.1 macros](https://docs.sqlc.dev/en/v1.31.1/reference/macros.html),
  [Canonical query mappings](../../../../schema/README.md#query-mappings),
  [PostgreSQL 18 LIKE](https://www.postgresql.org/docs/18/functions-matching.html#FUNCTIONS-LIKE),
  [PostgreSQL 18 aggregates](https://www.postgresql.org/docs/18/functions-aggregate.html),
  [PostgreSQL 18 timestamps](https://www.postgresql.org/docs/18/datatype-datetime.html),
  [pgx 5.13.0 codecs](https://github.com/jackc/pgx/tree/v5.13.0/pgtype),
  [Go 1.27.4 time zones](https://github.com/golang/go/blob/go1.27.4/src/time/zoneinfo.go)
- Work writes refresh grants under `FOR SHARE` on the organisation row.
  Customer and project row locks protect archives and versions. Work order
  locks protect task positions, versions and cascades. Budget changes lock
  the project before checking committed value, and assignment changes lock
  affected memberships in ascending ID order. Work order creation assigns
  its number with `UPDATE … RETURNING` on the organisation's counter. The
  number, command changes, version advances and activity records commit in
  the same transaction. Task deletion also removes comment and attachment
  metadata while retaining ancestry and withholding comment text in the
  activity records. The same transaction enqueues any notification batch
  or attachment deletion jobs before the response is returned.
  [PostgreSQL 18 row locks](https://www.postgresql.org/docs/18/explicit-locking.html#LOCKING-ROWS),
  [PostgreSQL 18 UPDATE](https://www.postgresql.org/docs/18/sql-update.html),
  [PostgreSQL 18 DELETE](https://www.postgresql.org/docs/18/sql-delete.html),
  [pgx 5.13.0 transactions](https://github.com/jackc/pgx/blob/v5.13.0/tx.go),
  [Laravel lifecycle decisions](https://github.com/TLB-Labs/web-benchmark/issues/41)

## Security verification

Gin's release starts at `x/net` 0.51.0, `x/crypto` 0.48.0 and
`quic-go` 0.59.0. These are raised in the Go module graph while keeping
Gin 1.12.0. The Go vulnerability database index used for verification was
modified on 2026-12-03 at 17:15 UTC.
[Gin release dependencies](https://github.com/gin-gonic/gin/blob/v1.12.0/go.mod),
[Go vulnerability database](https://go.dev/security/vuln/database)

| Module | Selected fix and advisories | Reachability |
| --- | --- | --- |
| `golang.org/x/net` | **0.62.0** includes the HTML parser and renderer fixes GO-2026-6860 and GO-2026-6866. It also includes earlier HTTP/2 framing and resource fixes GO-2026-4918, GO-2026-6603, GO-2026-6610 through GO-2026-6612 and GO-2026-6617, IDNA GO-2026-5026, DNS GO-2026-5942 and HTML GO-2026-5025, GO-2026-5027 through GO-2026-5030. [Release](https://go.googlesource.com/net/+/refs/tags/v0.62.0), [GO-2026-6860](https://pkg.go.dev/vuln/GO-2026-6860), [GO-2026-6866](https://pkg.go.dev/vuln/GO-2026-6866) | Gin imports HTTP/2, but this engine serves HTTP/1.1 without h2c. The affected HTML and DNS packages are absent from the entry's dependency list. |
| `golang.org/x/crypto` | **0.59.0** is the first release with the OpenPGP removal in GO-2026-5932. It includes SSH fixes GO-2026-5005, GO-2026-5006, GO-2026-5013 through GO-2026-5021, GO-2026-5023, GO-2026-5033, GO-2026-6303, GO-2026-6354 and GO-2026-6355. [Release](https://go.googlesource.com/crypto/+/refs/tags/v0.59.0), [GO-2026-5932](https://pkg.go.dev/vuln/GO-2026-5932), [GO-2026-6355](https://pkg.go.dev/vuln/GO-2026-6355) | Bcrypt is used for identity. SSH and OpenPGP are absent from the entry's dependency list. |
| `github.com/quic-go/quic-go` | **0.59.1** includes the HTTP/3 trailer memory-exhaustion fix GO-2026-5676. [Release](https://github.com/quic-go/quic-go/releases/tag/v0.59.1), [GO-2026-5676](https://pkg.go.dev/vuln/GO-2026-5676) | Gin's optional HTTP/3 server imports this module. The entry serves through its own `http.Server` and never invokes `RunQUIC`. |

On 2026-12-03, `govulncheck` **1.10.0** exited 0 with no vulnerabilities
found in the complete entry's offline production executable and the
matching source configuration. Both scans covered Go 1.27.4 and 50 modules.
The extracted executable had SHA-256
`4d7a36e04efa1098155d00440b19e2f395ce7b66cea03b107f3188596c615257`.

```sh
govulncheck -mode binary -show verbose "$gin_production_binary"
CGO_ENABLED=0 GOTOOLCHAIN=local govulncheck -mode source -show verbose ./cmd/web-benchmark
```

The binary check uses built symbols. The source scan and dependency list
support the reachability notes above. [govulncheck 1.10.0 modes and limitations](https://pkg.go.dev/golang.org/x/vuln/cmd/govulncheck@v1.10.0)

## Comments, attachments, activity records and dashboard

- Comments and attachments resolve parent visibility under the same work
  visibility rules as the surrounding hierarchy. Lists resolve the parent
  before unrelated paging parameters. Activity records preserve work order
  ancestry for deleted tasks and their contributions, withhold comment text
  and restrict report activity to the eligible requester. The sqlc activity
  query uses record types for full work visibility and lets PostgreSQL plan
  the exact total and ordered page separately. The dashboard
  counts visible work under the active hierarchy using one repeatable-read
  snapshot and the same business observation time for overdue counts and
  `asOf`.
  [PostgreSQL 18 transaction isolation](https://www.postgresql.org/docs/18/transaction-iso.html)
- Uploads use Gin's `Context.MultipartForm` with `Engine.MaxMultipartMemory`
  set to 256 KiB. Gin delegates to Go's `Request.ParseMultipartForm`, which
  spools larger files to disk. The route caps the request at 10,065,536
  bytes and the file at 10,000,000 bytes. Go collects repeated named
  values and files in slices. Gin's handler rejects duplicate and
  unexpected named parts with 422. Go can ignore unnamed parts.
  On Linux, the parser applies `filepath.Base` to the filename, removing
  slash-delimited directories. The handler validates the delivered name
  and rejects backslashes, control characters and dot names.
  `FileHeader.Header` exposes the full file-part Content-Type, including
  parameters, so the handler validates the parameters. Go exposes
  text-part values without their headers. The handler checks those values
  for UTF-8 and applies the parent field rules. It validates signatures
  and stores the canonical media type. Gin's ordinary multipart API
  provides all the data used here.
  [Gin 1.12.0 multipart API](https://github.com/gin-gonic/gin/blob/v1.12.0/context.go#L697-L715),
  [Go 1.27.4 form parser](https://pkg.go.dev/net/http@go1.27.4#Request.ParseMultipartForm),
  [Go 1.27.4 multipart API](https://pkg.go.dev/mime/multipart@go1.27.4)
- AWS SDK for Go v2 S3 1.117.1 uses the supplied endpoint, region and
  credentials, path-style addressing and the SDK's checksum and retry
  defaults. The entry supplies those options directly to `s3.New`,
  as the Go net/http entry does. Attachments upload from `FileHeader.Open` with a known length
  and seekable body, then repeat permission, visibility and lifecycle
  checks under the shared organisation lock and the work order or project
  lock before committing metadata. Comment and attachment mutations use the
  same parent locks.
  Gin's `DataFromReader` streams the full stored body through the web
  process with the stored type and safe attachment disposition. The
  handler checks attachment length against metadata before responding.
  Failed metadata commits or report publication can leave unused S3
  objects. There is no automated cleanup. Attachments receive signature
  checks only, and the entry implements no malware scan or range delivery.
  [Gin 1.12.0 streaming response](https://pkg.go.dev/github.com/gin-gonic/gin@v1.12.0#Context.DataFromReader),
  [S3 SDK](https://pkg.go.dev/github.com/aws/aws-sdk-go-v2/service/s3@v1.117.1),
  [S3 prototype](https://github.com/TLB-Labs/web-benchmark/tree/task/s3-clients/task-s3-clients/go)

## River workers and reports

- River 0.51.2 runs in one foreground process with one concurrent job on
  the default queue at baseline. Its 125-second job timeout and
  rescue age, three starts and 25-second soft stop carry over from the queue
  prototype. Retries wait two seconds, and discarded rows are retained
  indefinitely. River stops accepting jobs on SIGTERM. The platform
  enforces the 30-second process group deadline. The worker publishes
  readiness by atomic rename after River starts. Worker and web clients
  obtain PostgreSQL and RustFS endpoints from their configured bindings.
  [River client](https://pkg.go.dev/github.com/riverqueue/river@v0.51.2),
  [Queue prototype](https://github.com/TLB-Labs/web-benchmark/tree/prototype/queue-recovery/prototype-queue-recovery/river)
- River's migrator installs its tables, enum and function in the declared
  `wb_queue` bookkeeping schema. The entry role receives only schema usage,
  DML and sequence access. The queue inspection command returns counts
  for the default queue and exposes unfinished discarded reports as
  outstanding work until reconciliation. `InsertTx` commits job
  insertion with the business command, avoiding a commit-to-enqueue
  crash gap. A notification batch fixes active recipients and event
  snapshots under the shared organisation lock. The worker commits the
  effects and River acknowledgement together via `JobCompleteTx`. Mark-read
  updates only the caller’s unread rows. File-deletion
  retries use the original key and S3's idempotent delete.
  [River migration API](https://pkg.go.dev/github.com/riverqueue/river@v0.51.2/rivermigrate),
  [River transactional enqueue](https://pkg.go.dev/github.com/riverqueue/river@v0.51.2#Client.InsertTx),
  [River transactional completion](https://pkg.go.dev/github.com/riverqueue/river@v0.51.2#JobCompleteTx)
- Report requests lock the requester’s membership before checking the
  idempotency key. First acceptance
  captures the organisation time zone. The worker reads current requester
  eligibility and work visibility in one repeatable-read snapshot.
  Keyset batches bound result memory, and a temporary file holds the
  CSV for the known-length S3 PUT. The application encodes CSV fields
  explicitly because Go's CSV writer adds quotes to leading whitespace
  and can alter embedded CR and LF with its CRLF mode.
  [Go 1.27.4 CSV writer](https://github.com/golang/go/blob/go1.27.4/src/encoding/csv/writer.go),
  [PostgreSQL 18 timezone conversion](https://www.postgresql.org/docs/18/functions-datetime.html#FUNCTIONS-DATETIME-ZONECONVERT)
- Report attempts have a 120-second deadline and PostgreSQL also bounds
  publication by the remaining transaction time. Only the current River
  attempt can publish its unique S3 key, terminal state and eligible
  requester's notification. A killed final attempt may be discarded by
  River's rescuer without running a worker callback. A one-second
  reconciliation loop reads durable discarded job rows and atomically
  settles the report and notification. This is a version-specific gap
  filler on the River bookkeeping schema. Report failure can briefly
  lag the River discard.
  [River 0.51.2 rescuer](https://github.com/riverqueue/river/blob/v0.51.2/internal/maintenance/job_rescuer.go),
  [PostgreSQL 18 transaction timeout](https://www.postgresql.org/docs/18/runtime-config-client.html#GUC-TRANSACTION-TIMEOUT)

## Activity pagination

- The sqlc activity query sums exact counts across disjoint visibility branches and selects ordered page IDs independently. The second query joins actors for that page in the same snapshot. [Canonical index overlay](../../../../schema/index-overlays/v2.json)
