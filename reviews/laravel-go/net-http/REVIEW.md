# Review: laravel-go/net-http

- **Kind:** Independent agent review (cited sources). The reviewer authored neither the implementation nor its tuning.
- **Reviewer:** Claude Opus 5.5 (`claude-opus-5-5`)
- **Date:** 2026-12-09
- **Entry revision:** main `d1f3dfd2601f8f995df8282a0a31c08c3bb23ed7`. Small qualification ran at `6c3b4be`. `d1f3dfd` changed only `compliance/`, which the reviewed-input digest excludes.
- **Profile and rules:** `idiomatic-production`, rules revision `1`, allocations `baseline`, `core-scaling` and `memory-scaling`.
- **Verdict:** changes requested, on [#209](https://github.com/TLB-Labs/web-benchmark/issues/209) and [#210](https://github.com/TLB-Labs/web-benchmark/issues/210). Neither finding concerns correctness, security or measured performance.

## Scope digests

These are the reviewed-input digests from the retained qualifying Small passes. Each one recomputes from its qualification record, and every source, lock, schema and platform-rule file in those records matches `d1f3dfd`.

| Allocation | `reviewedInputSha256` (qualification at `6c3b4be`) |
|---|---|
| baseline | `f65d32d64fca253c42916ddef6604e77b30057831d576e35bb0ac4e57300cafd` |
| core-scaling | `78942a8d57a8d9676f84c887bd18efab3d61cacdb58638aa43879e9229ad27f0` |
| memory-scaling | `71cd49d3ccffef8fe30d06f695a61f6ee4a1b6aa4e7c6c785c0371560baecbdf` |

`review.scope` is deliberately left out of the manifest. The manifest lists its own `entry.yaml` under `sourceFiles`, so these digests change once the review block is edited. The orchestrator is fixing that on the platform side and will fill `scope` after re-qualification.

## What was checked

- **Pins and channel.** `go.laravel.com v0.1.1`, with ZIP SHA-256 `dc13cb2d…ff7`, matches the proxy download and the corrected value in #31 (Amendment 1 resolution). Go 1.27.4, pgx 5.12.0, `x/crypto` 0.59.0 and AWS SDK Go v2 S3 1.117.1 also match. The `beta` channel follows Amendment 1: it is inferred from the 2026-12-02 first-beta announcement, with the v0.1.1 release's `prerelease: false` recorded as evidence. `go build -mod=readonly -pgo=off -trimpath` with the pinned toolchain verifies `go.sum` against `sum.golang.org`. The Dockerfile works offline and refuses `go.sum` changes.
- **govulncheck.** govulncheck v1.10.0 (DB updated 2026-12-04) in source and binary modes found no vulnerabilities.
- **Framework production path (#31 Amendment 1).** Routing uses `Routes.Bare`/`router.JSON()`. Auth is the `auth.Via(bearerUser)` guard: a canonical 43-character bearer, SHA-256 digest join to `users` with expiry on every request, no last-used write. Grants and visibility come from typed policy middleware that reads the active membership fresh. `web.Errors.Render` produces Problem Details. Uploads use the documented `Router.Handle` raw route. Verified in released code: `WrapHandler` defers the raw handler's stream until the middleware chain returns ([web/standard.go](https://github.com/laravel/go-framework/blob/v0.1.1/web/standard.go)). The handler therefore escapes the finished snapshot with `db.Outside` ([db/context.go](https://github.com/laravel/go-framework/blob/v0.1.1/db/context.go)) and rechecks permission, visibility and lifecycle under the organisation lock before committing metadata. The stock `serve` command runs behind nginx with framework timeouts and a 20 s graceful shutdown. `GOMEMLIMIT` is set explicitly, and the effective `GOMAXPROCS` is logged.
- **Data access.** Every query-builder raw fragment (`WhereRaw`, `SelectRaw`, `OrderByRaw`) concatenates code constants only, and request values are bound with `?`. Write commands take the organisation row lock, then the project and member locks in ID order. Reads use a `REPEATABLE READ READ ONLY` snapshot that the entry sets itself, because v0.1.1 starts transactions with default options.
- **Jobs.** The first-party PostgreSQL queue enqueues after commit (`db.AfterCommit`), and the crash gap is disclosed. The worker runs at concurrency 1 with a 60 s lease, a 15 s heartbeat, three reserved starts, 2 s backoff and a 120 s job timeout. The `queue.Failer` adapter (`app/jobs/database.go`) deletes the reservation by queue, payload and attempt, inserts `failed_jobs` and settles the terminal report and notification in one transaction. Report publication locks the live lease (`LockAttempt`) and checks the attempt number and the wall deadline. This is the path the #87 prototype witnessed.
- **Storage.** The entry falls back to AWS SDK Go v2 S3 with default checksums, known-length seekable PUTs and streamed GETs, as resolved in #31 ([#87 result](https://github.com/TLB-Labs/web-benchmark/issues/87#issuecomment-7376580961)).
- **Tuning.** All three receipts hold values inside the registered candidates: web pool 10/4/10, `GOMAXPROCS` 6/2/6, queue concurrency 1 and worker pool 2, at most 10 + 2 + 2 connections against the 24-session cap. Every confirmation was limited by the database and the load generator at 2500, and the limits are recorded in the sweep.

## Findings

1. **should-fix, spec conformance: [#209](https://github.com/TLB-Labs/web-benchmark/issues/209).** The runtime is `debian:trixie-slim` as UID 65532, not the "non-root static Debian 13 runtime" that #31 fixes. The worker argv depends on `sh -ec` to expand `QUEUE_CONCURRENCY`. The source record names the image but does not justify it.
2. **should-fix, evidence accuracy: [#210](https://github.com/TLB-Labs/web-benchmark/issues/210).** SOURCE.md still describes the 33-operation build-phase scope (#88/#89) and says the manifest "leaves tuning unfrozen". The entry implements all 50 operations, and all three allocations are frozen.
3. **disclosure: engineering judgement on write serialisation.** Every organisation command takes the organisation row lock. The source record states this. List it as a known limitation.

## Known limitations (to show with results)

- Beta channel, inferred from the launch announcement. The v0.1.1 GitHub release is not flagged prerelease.
- Enqueue happens after commit: a crash between commit and dispatch can lose notification or deletion work, or leave a report queued.
- The `queue.Failer` adapter matches the reservation by payload and reads the pinned v1 queue envelope. A re-pin must recheck it.
- The first-party S3 disk was not used because it lacks the required checksum behaviour. The entry uses the AWS SDK fallback that the spec approved.
- No login throttling, invitation email or email ownership verification (contract scope). Orphaned S3 objects are possible after a failed metadata commit or an interrupted report. Writes are serialised per organisation.
