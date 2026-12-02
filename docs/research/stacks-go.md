# Recommended production stacks: net/http and Gin

Research for [ticket #7](https://github.com/TLB-Labs/web-benchmark/issues/7). Checked 2026-12-02. Nothing was built or run. **Doc** marks what an official or project source says; **Pick** marks this note's own recommendation.

## Summary

- **Releases:** Go 1.27.4 (2026-11-10) and Gin v1.12.0 (2026-02-28).
- **Neither project prescribes a full stack.** The Go docs cover `database/sql` and name GORM and ent as popular ORMs. Gin's site covers `database/sql`, GORM, Redis sessions, `slog` and validator v10. I found no advice in the pages read on jobs, S3, password hashing or authorisation, so those rows are ecosystem picks.
- **Pick, shared by both entries:** pgx v5 with `pgxpool`, sqlc, goose, argon2id from `x/crypto`, opaque tokens (hashed in PostgreSQL, cached in Redis), explicit tenant and role checks, River, AWS SDK for Go v2, go-redis v9, `log/slog` JSON, a configured `http.Server`, and a distroless static image.
- **Where they differ:** net/http uses `ServeMux` patterns, handler wrapping and an explicit validator call. Gin uses its router, middleware, `ShouldBindJSON` and bundled validator.
- **Main open choice:** sqlc and pgx, or GORM. pgx's own README backs the native interface for PostgreSQL-only apps; Gin's docs show `database/sql` and GORM.
- **Two traps:** Gin v1.12.0's own `go.mod` pins old `x/net`, `x/crypto` and quic-go. And default pool sizes differ in how they react to CPU caps, so set them explicitly.

## Versions

Go: [go.dev/dl](https://go.dev/dl/?mode=json) lists 1.27.4 and 1.26.11 as stable; [release dates](https://go.dev/doc/devel/release) give 1.27.0 as 2026-08-19 and 1.27.4 as 2026-11-10. Each major release is [supported until two newer majors exist](https://go.dev/doc/devel/release).

The rest come from the Go module proxy's `@latest` (linked). Dates are the proxy's version times.

| Module | Version | Date |
|---|---|---|
| `github.com/gin-gonic/gin` | [v1.12.0](https://proxy.golang.org/github.com/gin-gonic/gin/@latest) | 2026-02-28 |
| `github.com/jackc/pgx/v5` | [v5.13.0](https://proxy.golang.org/github.com/jackc/pgx/v5/@latest) | 2026-11-11 |
| `github.com/sqlc-dev/sqlc` | [v1.31.1](https://proxy.golang.org/github.com/sqlc-dev/sqlc/@latest) | 2026-04-22 |
| `gorm.io/gorm` | [v1.31.2](https://proxy.golang.org/gorm.io/gorm/@latest) | 2026-06-22 |
| `gorm.io/driver/postgres` | [v1.6.3](https://proxy.golang.org/gorm.io/driver/postgres/@latest) | 2026-09-14 |
| `entgo.io/ent` | [v0.14.6](https://proxy.golang.org/entgo.io/ent/@latest) | 2026-03-17 |
| `github.com/uptrace/bun` | [v1.3.0](https://proxy.golang.org/github.com/uptrace/bun/@latest) | 2026-10-01 |
| `github.com/pressly/goose/v3` | [v3.30.2](https://proxy.golang.org/github.com/pressly/goose/v3/@latest) | 2026-11-25 |
| `github.com/golang-migrate/migrate/v4` | [v4.20.1](https://proxy.golang.org/github.com/golang-migrate/migrate/v4/@latest) | 2026-09-09 |
| `github.com/go-playground/validator/v10` | [v10.30.6](https://proxy.golang.org/github.com/go-playground/validator/v10/@latest) | 2026-10-29 |
| `golang.org/x/crypto` | [v0.59.0](https://proxy.golang.org/golang.org/x/crypto/@latest) | 2026-11-11 |
| `github.com/alexedwards/argon2id` | [v1.0.0](https://proxy.golang.org/github.com/alexedwards/argon2id/@latest) | 2023-10-21 |
| `github.com/golang-jwt/jwt/v5` | [v5.4.0](https://proxy.golang.org/github.com/golang-jwt/jwt/v5/@latest) | 2026-11-30 |
| `github.com/appleboy/gin-jwt/v3` | [v3.7.0](https://proxy.golang.org/github.com/appleboy/gin-jwt/v3/@latest) | 2026-11-28 |
| `github.com/alexedwards/scs/v2` | [v2.9.0](https://proxy.golang.org/github.com/alexedwards/scs/v2/@latest) | 2025-04-17 |
| `github.com/gin-contrib/sessions` | [v1.1.4](https://proxy.golang.org/github.com/gin-contrib/sessions/@latest) | 2026-11-08 |
| `github.com/casbin/casbin/v3` | [v3.10.0](https://proxy.golang.org/github.com/casbin/casbin/v3/@latest) | 2026-01-25 |
| `github.com/riverqueue/river` | [v0.51.2](https://proxy.golang.org/github.com/riverqueue/river/@latest) | 2026-11-09 |
| `github.com/hibiken/asynq` | [v0.26.0](https://proxy.golang.org/github.com/hibiken/asynq/@latest) | 2026-02-03 |
| `github.com/aws/aws-sdk-go-v2/service/s3` | [v1.117.1](https://proxy.golang.org/github.com/aws/aws-sdk-go-v2/service/s3/@latest) | 2026-12-01 |
| `github.com/aws/aws-sdk-go-v2/feature/s3/transfermanager` | [v0.6.1](https://proxy.golang.org/github.com/aws/aws-sdk-go-v2/feature/s3/transfermanager/@latest) | 2026-12-01 |
| `github.com/minio/minio-go/v7` | [v7.4.1](https://proxy.golang.org/github.com/minio/minio-go/v7/@latest) | 2026-10-12 |
| `github.com/redis/go-redis/v9` | [v9.24.1](https://proxy.golang.org/github.com/redis/go-redis/v9/@latest) | 2026-11-27 |
| `github.com/redis/rueidis` | [v1.0.80](https://proxy.golang.org/github.com/redis/rueidis/@latest) | 2026-11-16 |
| `github.com/gin-contrib/slog` | [v1.2.5](https://proxy.golang.org/github.com/gin-contrib/slog/@latest) | 2026-11-08 |
| `github.com/rs/zerolog` | [v1.35.1](https://proxy.golang.org/github.com/rs/zerolog/@latest) | 2026-04-20 |
| `go.uber.org/zap` | [v1.28.0](https://proxy.golang.org/go.uber.org/zap/@latest) | 2026-04-28 |
| `golang.org/x/net` | [v0.63.0](https://proxy.golang.org/golang.org/x/net/@latest) | 2026-11-17 |
| `github.com/bytedance/sonic` | [v1.15.5](https://proxy.golang.org/github.com/bytedance/sonic/@latest) | 2026-10-26 |

Version notes:

- **Gin:** v1.12.0 is the [newest release](https://github.com/gin-gonic/gin/releases). Its [CI matrix](https://github.com/gin-gonic/gin/blob/v1.12.0/.github/workflows/gin.yml) tested Go 1.25 and 1.26; [master](https://github.com/gin-gonic/gin/blob/master/.github/workflows/gin.yml) tests 1.26 and 1.27. So v1.12.0 on Go 1.27 is expected under Go's compatibility promise, but not in that release's matrix. Master had [46 commits after v1.12.0](https://github.com/gin-gonic/gin/compare/v1.12.0...master) on the check date, including default `ReadHeaderTimeout` in the `Run` methods, a router panic fix and dependency patches.
- **Gin dependencies:** [v1.12.0's go.mod](https://github.com/gin-gonic/gin/blob/v1.12.0/go.mod) requires `x/net` v0.51.0, `x/crypto` v0.48.0 and quic-go v0.59.0. The Go vulnerability database lists fixes above those versions, for example [GO-2026-6603](https://vuln.go.dev/ID/GO-2026-6603.json) (`x/net` fixed in 0.60.0) and [GO-2026-5676](https://vuln.go.dev/ID/GO-2026-5676.json) (quic-go fixed in 0.59.1). I did not check whether a Gin API reaches the affected code; `govulncheck` on the built entry would. **Pick:** raise these in the Gin entry's `go.mod` and record it.
- **Casbin** moved to [apache/casbin](https://github.com/apache/casbin). Its [v3.11.0 go.mod](https://github.com/apache/casbin/blob/v3.11.0/go.mod) still declares `github.com/casbin/casbin/v3`, where the proxy's latest is v3.10.0. Not needed for the pick below.
- **pgx:** v5.13.0 is in the [changelog](https://github.com/jackc/pgx/blob/master/CHANGELOG.md), with one security fix; the GitHub releases page stops at v5.11.0.

## What applies to both

### HTTP, JSON and Go 1.27

- **Doc:** Since Go 1.22, `ServeMux` supports method and wildcard patterns, `Request.PathValue`, and automatic 405 replies ([blog](https://go.dev/blog/routing-enhancements)). A third-party router is optional for net/http.
- **Doc:** In Go 1.27 `encoding/json` is backed by the v2 implementation, with unmarshal "significantly faster" and marshal at parity. `encoding/json/v2` is available but migration is not required, and `uuid` is a new standard package ([1.27 notes](https://go.dev/doc/go1.27)).
- **Doc:** Gin uses `encoding/json` unless built with the `go_json`, `jsoniter` or `sonic` tag ([source](https://github.com/gin-gonic/gin/tree/v1.12.0/codec/json), [docs](https://gin-gonic.com/en/docs/build-tags/json-replacement/)). Gin pins sonic v1.15.0, whose [README](https://github.com/bytedance/sonic/blob/v1.15.0/README.md) covers Go 1.18 to 1.25; [current sonic](https://github.com/bytedance/sonic) covers up to 1.27. **Pick:** default JSON for both, so the comparison measures frameworks rather than a JSON library.

### Data access and migrations

- **Doc:** Go's docs present `database/sql` as the standard route and list GORM and ent as popular ORMs ([Accessing databases](https://go.dev/doc/database/)).
- **Doc:** pgx says its native interface is faster than `database/sql`, and recommends it when the app targets only PostgreSQL and no other library needs `database/sql` ([README](https://github.com/jackc/pgx)).
- **Doc:** sqlc generates typed Go from SQL and supports pgx v5 ([guide](https://docs.sqlc.dev/en/latest/guides/using-go-and-pgx.html)); it calls pgx the default PostgreSQL package since lib/pq entered maintenance mode (sqlc's statement). Gin's examples still import [`lib/pq`](https://gin-gonic.com/en/docs/server-config/database/).
- **Doc:** Gin's docs show GORM as an option ([database guide](https://gin-gonic.com/en/docs/server-config/database/)). GORM wraps single writes in a transaction and [recommends disabling that for performance](https://gorm.io/docs/performance.html); its driver [uses pgx v5](https://github.com/go-gorm/postgres/blob/master/go.mod).
- **Doc:** goose handles SQL migrations, can embed them and has a PostgreSQL driver ([README](https://github.com/pressly/goose)). sqlc reads goose, golang-migrate, dbmate and Atlas migration files ([DDL docs](https://docs.sqlc.dev/en/latest/howto/ddl.html)). GORM's AutoMigrate never drops unused columns, and GORM points to Atlas for planned migrations ([docs](https://gorm.io/docs/migration.html)).
- **Pick:** pgx, sqlc and goose, with migrations run as a separate step. **Credible alternative:** GORM, where the entry represents ORM use. The two are not interchangeable in a benchmark: GORM's default write transactions alone change the query count.

### Validation

- **Doc:** Gin validates `binding` tags through `go-playground/validator/v10` ([security guide](https://gin-gonic.com/en/docs/middleware/security-guide/)). It builds the validator [with no options](https://github.com/gin-gonic/gin/blob/v1.12.0/binding/default_validator.go). validator recommends `WithRequiredStructEnabled`, which becomes default in v11 ([options.go](https://github.com/go-playground/validator/blob/master/options.go)). Unknown JSON fields are accepted unless `EnableDecoderDisallowUnknownFields` is set ([source](https://github.com/gin-gonic/gin/blob/v1.12.0/binding/json.go)).
- **Doc:** net/http supplies no validator.
- **Pick:** validator v10 in both, configured identically, including unknown-field and empty-body rules. validator's README [asks for maintainers](https://github.com/go-playground/validator). Cross-field and database-backed rules stay in application code.

### Authentication and passwords

- **Doc:** OWASP prefers Argon2id at a minimum of 19 MiB, 2 iterations, parallelism 1; bcrypt is for legacy systems ([cheat sheet](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)). `x/crypto/argon2` quotes RFC 9106's 64 MiB, time 3, threads 4 as the second recommended option ([docs](https://pkg.go.dev/golang.org/x/crypto/argon2)).
- **Pick:** `argon2.IDKey` with fixed parameters, set identically across all 8 codebases. Do not use `alexedwards/argon2id`'s defaults: its source says they are for development and testing, and parallelism is [`runtime.NumCPU()`](https://github.com/alexedwards/argon2id/blob/master/argon2id.go), so the cost would change with the core cap. Memory-hard hashing also sets the memory ceiling for concurrent logins.
- **Doc:** Gin's docs recommend sessions when easy revocation matters and JWT for stateless authentication; for production they suggest Redis-backed sessions ([session guide](https://gin-gonic.com/en/docs/middleware/session-management/)). `gin-contrib/sessions` uses [redigo and redistore](https://github.com/gin-contrib/sessions/blob/master/redis/redis.go), so it adds a second Redis client. On net/http, scs supports a [go-redis store](https://github.com/alexedwards/scs) and token renewal against fixation.
- **Pick:** an opaque random bearer token, stored hashed in PostgreSQL and cached in Redis, as a small shared package. Use JWT (`golang-jwt/jwt/v5`, or `gin-jwt/v3` on Gin) only if the spec requires stateless tokens. v5.4.0 [tightens validation](https://github.com/golang-jwt/jwt/releases), and its README warns to verify `alg` explicitly. For cookie sessions, net/http has [`CrossOriginProtection`](https://github.com/golang/go/blob/go1.27.4/src/net/http/csrf.go) (Go 1.25+).

### Authorisation and tenancy

- **Doc:** neither project documents a recommended authorisation library in the pages read. Casbin supports [RBAC with domains/tenants](https://github.com/apache/casbin); `gin-contrib/authz` wraps [Casbin v2](https://github.com/gin-contrib/authz/blob/master/go.mod).
- **Doc:** PostgreSQL row-level security denies by default once enabled, but owners and `BYPASSRLS` roles normally bypass it ([docs](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)).
- **Pick:** explicit policy functions plus a tenant column in every query. sqlc queries take `tenant_id` as a required argument, which keeps that visible in review. RLS is a credible second line of defence, but it needs a per-transaction setting and a non-owner role, and it should be decided for all entries together.

### Background jobs

- **Doc:** River stores jobs in PostgreSQL and can enqueue in the caller's transaction, so a job exists only if the transaction commits ([README](https://github.com/riverqueue/river)). Its `riverpgxv5` driver takes a `pgxpool.Pool` ([drivers](https://riverqueue.com/docs/database-drivers)). River's coordinator needs direct PostgreSQL for `LISTEN/NOTIFY`, not PgBouncer ([PgBouncer guide](https://riverqueue.com/docs/pgbouncer)). Default job timeout is one minute ([client.go](https://github.com/riverqueue/river/blob/master/client.go)).
- **Doc:** Asynq uses Redis, gives at-least-once execution, and warns that its API may change before v1.0; some Lua scripts may not work with Redis Cluster ([README](https://github.com/hibiken/asynq)). Its concurrency defaults to [`NumCPU`](https://github.com/hibiken/asynq/blob/master/server.go).
- **Pick:** River, as a separate worker process or container. It puts job load on PostgreSQL; Asynq would put it on Redis. Both are pre-1.0, so pin them. If other entries use Redis queues, the database load profile differs and should be disclosed.

### File storage

- **Doc:** `feature/s3/transfermanager` became generally available on 2026-01-30 and replaced `feature/s3/manager`, which is [marked deprecated](https://pkg.go.dev/github.com/aws/aws-sdk-go-v2/feature/s3/manager) ([announcement](https://github.com/aws/aws-sdk-go-v2/discussions/3306)). It is still v0.x. Parts of the AWS developer guide still show the old [manager](https://docs.aws.amazon.com/sdk-for-go/v2/developer-guide/sdk-utilities-s3.html).
- **Doc:** the S3 client calculates CRC32 checksums by default; `RequestChecksumCalculation` can be set to `when_required` ([S3 changelog](https://github.com/aws/aws-sdk-go-v2/blob/main/service/s3/CHANGELOG.md)). An S3-compatible server must accept this or the client must be configured. I did not test against the project's server.
- **Doc:** minio-go targets any S3-compatible storage ([README](https://github.com/minio/minio-go)).
- **Pick:** AWS SDK v2 `service/s3`, with `transfermanager` only if multipart is needed. minio-go is the credible alternative. Use `http.MaxBytesReader` on uploads; Gin's docs [recommend it](https://gin-gonic.com/en/docs/routing/upload-file/limit-bytes/).

### Redis

- **Doc:** go-redis calls itself the official Go client and supports Redis 8.0 to 8.8; Redis 7.0+ is expected to work but not officially supported ([README](https://github.com/redis/go-redis)). Pool size defaults to [10 x `GOMAXPROCS`](https://github.com/redis/go-redis/blob/v9.24.1/options.go).
- **Pick:** go-redis v9 for cache, sessions and rate limits. rueidis is a credible alternative (Redis org, v1.0.80).

### Logging

- **Doc:** `log/slog` is standard; its docs call `LogAttrs` the most efficient form ([pkg](https://pkg.go.dev/log/slog)). Gin documents slog JSON middleware and zerolog, and advises JSON in production with request IDs ([guide](https://gin-gonic.com/en/docs/logging/structured-logging/)).
- **Pick:** slog JSON to stdout in both, using `gin.New()` plus `Recovery` and custom middleware rather than `gin.Default()`, whose logger is human-readable text. zap and zerolog are credible alternatives. The log level and whether request logs are on must be the same in all entries.

### Server, workers and runtime

- **Doc:** `http.Server` timeouts are unlimited by default; zero `ReadHeaderTimeout` falls back to `ReadTimeout`, and `IdleTimeout` likewise. `ReadHeaderTimeout` is preferred by most users over `ReadTimeout` ([source](https://github.com/golang/go/blob/go1.27.4/src/net/http/server.go)). `Server.Shutdown` drains in-flight requests.
- **Doc:** Gin recommends passing the router to your own `http.Server` for production settings ([custom config](https://gin-gonic.com/en/docs/server-config/custom-http-config/)). In v1.12.0 `Run` builds a server [with no timeouts](https://github.com/gin-gonic/gin/blob/v1.12.0/gin.go). Set `GIN_MODE=release` ([deployment](https://gin-gonic.com/en/docs/deployment/)) and restrict trusted proxies, since Gin [trusts all by default](https://gin-gonic.com/en/docs/server-config/trusted-proxies/).
- **Doc:** Go runs one process. Since Go 1.25, `GOMAXPROCS` respects a cgroup CPU bandwidth limit and updates at runtime ([1.25 notes](https://go.dev/doc/go1.25)); fractional limits are [rounded up](https://go.dev/blog/container-aware-gomaxprocs). With a container memory limit, the GC guide advises a memory limit with 5-10% headroom ([GC guide](https://go.dev/doc/gc-guide)). Green Tea is the default GC since 1.26, with 10-40% lower GC overhead expected in GC-heavy programs ([1.26 notes](https://go.dev/doc/go1.26)).
- **Doc:** PGO builds improve performance by about 2-14% on Go's benchmarks, using `default.pgo` in the main package ([PGO](https://go.dev/doc/pgo)). It is credible but needs a representative profile, so decide it for all entries (no equivalent may exist elsewhere). **Pick:** off in the first release, unless the spec allows build-time tuning for everyone.
- **Pick:** one API process plus one worker process. Set `GOMEMLIMIT` to about 90-95% of the memory cap, leave `GOGC` at default, and leave `GOMAXPROCS` automatic.

### Connection pooling

- **Doc:** `pgxpool` `MaxConns` defaults to [the greater of 4 or `runtime.NumCPU()`](https://github.com/jackc/pgx/blob/v5.13.0/pgxpool/pool.go), `MaxConnLifetime` to 1 hour, `MaxConnIdleTime` to 30 minutes. `NumCPU` is the [CPUs usable by the process at startup](https://pkg.go.dev/runtime#NumCPU), so a CPU quota (as opposed to a cpuset) does not lower it, whereas `GOMAXPROCS` does react to the quota.
- **Doc:** `database/sql` has no open-connection limit by default and keeps 2 idle connections ([docs](https://go.dev/doc/database/manage-connections)).
- **Doc:** pgx prepares and caches statements by default (cache size 512); with a pooler that lacks protocol-level prepared statements, it suggests exec or simple-protocol mode ([conn.go](https://github.com/jackc/pgx/blob/v5.13.0/conn.go)).
- **Pick:** set `MaxConns` explicitly for API and worker pools, and set `go-redis` `PoolSize` explicitly, so core caps do not silently change them. The number should come from the hardware ticket, not from a default. Gin's docs show 25 open and 10 idle as an example value only.

### Container image

- **Doc:** distroless `gcr.io/distroless/static-debian13` is about 2 MiB, with a `nonroot` tag ([README](https://github.com/GoogleContainerTools/distroless)). Its Go example builds with [`CGO_ENABLED=0`](https://github.com/GoogleContainerTools/distroless/blob/main/examples/go/Dockerfile). Docker advises [multi-stage builds](https://docs.docker.com/build/building/best-practices/).
- **Doc:** `golang:1.27.4-trixie` exists on Docker Hub ([tag](https://hub.docker.com/v2/repositories/library/golang/tags/1.27.4-trixie), updated 2026-12-01, digest `sha256:0265811751813d84b20ece57dc7af6c2f9832595c5e8dc3d138f05aca9f9bf28`).
- **Pick:** build with `golang:1.27.4-trixie`, run on `static-debian13:nonroot`, both by digest. An Alpine runtime image is the usual alternative; I did not compare sizes.

## Side by side

| Area | net/http | Gin |
|---|---|---|
| Routing | `ServeMux` patterns | Gin router |
| Binding and validation | `json.Decoder` plus validator v10 | `ShouldBindJSON`, bundled validator v10 |
| Middleware | handler wrapping | `gin.HandlerFunc`, gin-contrib |
| Server | `http.Server` | own `http.Server` around `router.Handler()` |
| Data, jobs, S3, Redis, hashing, logging, image | shared picks | shared picks |

The two entries can share the packages below the handler layer. The map says no implementation is a template for the others; how far that bars shared Go code is a decision for its owner.

## Not verified

- No build, test or benchmark was run; compile compatibility of these exact versions together is unchecked.
- Reachability of the advisories in Gin's dependencies.
- S3 checksum behaviour against the chosen storage server.
- PgBouncer, PostgreSQL and Redis server versions, which are other tickets' decisions.
- Docker's official Go guide: the URLs I tried (`docs.docker.com/guides/golang/` and variants) returned 404, so I cite distroless and Docker's best practices instead.
- Multi-tenant JSON API guidance specifically: neither project's docs, in the pages read, describe one.
