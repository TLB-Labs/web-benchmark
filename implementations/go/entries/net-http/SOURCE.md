# Go net/http source record

The stable entry uses the `net/http` standard library from Go 1.27.4 and an
independent Go module. Review is pending for the idiomatic-production profile
and all three allocations. This build phase covers the operations listed in
[compliance-scope.txt](compliance-scope.txt).

## Build and serving

| Choice | Evidence and reason |
| --- | --- |
| Go 1.27.4 on Linux amd64 | The Go project published 1.27.4 as a maintenance release. The manifest pins the source release and the Linux amd64 manifests of the official Go trixie builder and Debian trixie-slim runtime. The builder checks the installed Go release. `CGO_ENABLED=0` builds a static executable. The runtime runs it as UID/GID 65532. [Go release](https://go.dev/doc/devel/release#go1.27.4), [Go image source](https://github.com/docker-library/golang/blob/6aa5c5f09346fb65fdefa941a23eb3cb25ba7b1a/1.27/trixie/Dockerfile), [Debian image source](https://github.com/debuerreotype/docker-debian-artifacts/tree/865e49bb5782df1fa4b4c4d8d474e3583b67bfda) |
| Offline build | The staging script fetches Go module proxy artifacts from the committed dependency lock. The offline builder resolves with that proxy alone and verifies the module checksums using `go.sum`. It rejects any change to the sums. The sqlc 1.31.1 release archive, canonical schema input and IANA 2026f inventory are SHA-256-pinned in [artifacts.toml](artifacts.toml). The build regenerates sqlc output and compares it with the committed files. `-pgo=off` disables Go's automatic `default.pgo` lookup. The entry uses the stock linker, compiler and allocator with `-trimpath` for reproducibility. [Go command](https://pkg.go.dev/cmd/go@go1.27.4), [Go module authentication](https://go.dev/ref/mod#authenticating), [sqlc 1.31.1 release](https://github.com/sqlc-dev/sqlc/releases/tag/v1.31.1) |
| HTTP lifecycle | A method-aware `ServeMux` serves HTTP on the platform's loopback address. Go's accepted TCP connections have `TCP_NODELAY` enabled by default. nginx supplies the access log and request ID. Go sends synchronous JSON operational logs to stderr at info and above, omitting raw request data, panic values and driver messages. No framework-specific reverse proxy or supervisor is required. [ServeMux and Server](https://pkg.go.dev/net/http@go1.27.4), [TCP implementation](https://github.com/golang/go/blob/go1.27.4/src/net/tcpsock.go), [slog JSON handler](https://pkg.go.dev/log/slog@go1.27.4#NewJSONHandler) |
| Timeouts and readiness | The upstream server sets a 5 s header, 10 s read, 10 s write and 60 s idle timeout, plus a 32 KiB header limit. nginx supplies shared client, buffering and upstream limits. The server stops accepting connections on SIGTERM and waits up to 20 s for active requests before closing connections. Liveness is a process probe. Readiness uses a 1 s pgx pool ping, returning the common 503 when PostgreSQL is unreachable. [http.Server](https://pkg.go.dev/net/http@go1.27.4#Server), [signals](https://pkg.go.dev/os/signal@go1.27.4#NotifyContext), [pgx pool](https://pkg.go.dev/github.com/jackc/pgx/v5@v5.13.0/pgxpool#Pool.Ping) |
| Runtime and pool budgets | Leave `GOMAXPROCS` to Go's affinity-aware runtime and record the effective value. Set `GOMEMLIMIT` to 3072 MiB with a 4 GiB cap and 768 MiB with a 1 GiB cap to leave space for nginx and memory outside Go's soft limit. Use one web process. Maximum web pool connections are 12 at baseline and under memory scaling, and 8 under core scaling. Registered candidates are in the manifest, with a database role ceiling of 24. The pool has no overflow and starts with zero idle or warm connections. Keep pgx's liveness check for connections idle over one second, one-hour lifetime with five-minute jitter, 30-minute idle lifetime and one-minute pool maintenance. Set the dial timeout to two seconds. [Go runtime](https://pkg.go.dev/runtime@go1.27.4), [pgx pool settings](https://github.com/jackc/pgx/blob/v5.13.0/pgxpool/pool.go) |

## Canonical persistence and API gap fillers

- **SQL and bookkeeping.** sqlc 1.31.1 generates pgx 5.13.0 queries and types
  from canonical DDL. PostgreSQL identity IDs map to `int64` and are rendered
  as decimal strings. Nullable IDs use pointers and required timestamps use
  `time.Time` on explicit UTC connections. Queries include organisation IDs
  in directory lookups, joins and mutations. Goose 3.30.2 runs separately
  with the preparation credential. The `EnsureDBVersionContext` entry point initializes only its version-0
  ledger. Its table and identity
  sequence are the two declared exclusions. Web startup uses the platform's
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
  for grants, rows and totals. Commands take row locks on the organisation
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
  organisation and work visibility before counting or paging. Customer name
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
- **Commands.** Work commands share the organisation lock with directory
  edits and refresh actor permissions under that lock. Mutations that affect
  committed value lock the project before the budget check and before
  affected memberships, which lock in ascending numeric ID order.
  Schedules use half-open comparisons with full stored precision.
  Work order numbering updates the organisation's counter with
  `UPDATE … RETURNING` in the same transaction as creation. Versions,
  cascades and Activity records commit in that transaction. Task deletion
  also removes comment and attachment metadata while recording ancestry
  and withholding comment text. The command transaction commits before the
  response, providing the boundary for later delivery work.
  [PostgreSQL 18 row locking](https://www.postgresql.org/docs/18/explicit-locking.html#LOCKING-ROWS),
  [PostgreSQL 18 UPDATE](https://www.postgresql.org/docs/18/sql-update.html),
  [PostgreSQL 18 DELETE](https://www.postgresql.org/docs/18/sql-delete.html),
  [pgx transaction helper](https://pkg.go.dev/github.com/jackc/pgx/v5@v5.13.0#BeginTxFunc)

## Later operations

River 0.51.2 is the prescribed PostgreSQL queue, with transactional enqueue,
a 125 s job timeout, 125 s rescue age, three attempts and 25 s soft stop.
The storage choice is AWS SDK for Go v2 S3 1.117.1 with path style, a configured
endpoint and known-length seekable uploads with SDK checksum defaults.
Those operations are outside the current compliance scope. The manifest
declares a null queue and no worker. The platform starts the declared RustFS
service to prepare and verify the shared Small dataset. The web process uses
PostgreSQL alone in this build phase. [River API](https://pkg.go.dev/github.com/riverqueue/river@v0.51.2),
[queue prototype](https://github.com/TLB-Labs/web-benchmark/tree/prototype/queue-recovery/prototype-queue-recovery/river),
[S3 SDK](https://pkg.go.dev/github.com/aws/aws-sdk-go-v2/service/s3@v1.117.1),
[storage prototype](https://github.com/TLB-Labs/web-benchmark/tree/task/s3-clients/task-s3-clients/go)
