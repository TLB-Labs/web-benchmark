# Review: gin/net-http

- **Kind:** Independent agent review (cited sources). The reviewer authored neither the implementation nor its tuning.
- **Reviewer:** Claude Opus 5.5 (`claude-opus-5-5`)
- **Date:** 2026-12-09
- **Entry revision:** main `d1f3dfd2601f8f995df8282a0a31c08c3bb23ed7`. Small qualification ran at `6c3b4be`. `d1f3dfd` changed only `compliance/`, which the reviewed-input digest excludes.
- **Profile and rules:** `idiomatic-production`, rules revision `1`, allocations `baseline`, `core-scaling` and `memory-scaling`.
- **Verdict:** changes requested, on [#208](https://github.com/TLB-Labs/web-benchmark/issues/208) and [#209](https://github.com/TLB-Labs/web-benchmark/issues/209).

## Scope digests

These are the reviewed-input digests from the retained qualifying Small passes. Each one recomputes from its qualification record, and every source, lock, schema and platform-rule file in those records matches `d1f3dfd`.

| Allocation | `reviewedInputSha256` (qualification at `6c3b4be`) |
|---|---|
| baseline | `e7b2a79d776ec05e7367f3aa97ed948d8c5e594c3d52fdd1c6d9e20a1d7af7d2` |
| core-scaling | `cfc1b26f4c0024ac0cbbfceba6755fc7a7e633e50bbb0c62d919445567673710` |
| memory-scaling | `bb4d71629650ec781c7aa40695735953f148dcb9bd8329849076b09a3b965006` |

`review.scope` is deliberately left out of the manifest. The manifest lists its own `entry.yaml` under `sourceFiles`, so these digests change once the review block is edited. The orchestrator is fixing that on the platform side and will fill `scope` after re-qualification.

## What was checked

- **Pins and locks.** Gin 1.12.0 (`prerelease: false`), Go 1.27.4, pgx 5.13.0, sqlc 1.31.1, goose 3.30.2, validator 10.30.6, River 0.51.2 and AWS SDK Go v2 S3 1.117.1 all match #31. Every proxy ZIP SHA-256 in `entry.yaml` and `artifacts.toml` matches the archive downloaded from `proxy.golang.org`. `go build -mod=readonly -pgo=off -trimpath` with the pinned toolchain verifies `go.sum` against `sum.golang.org` and builds cleanly. The Dockerfile works offline, regenerates and diffs sqlc output, and refuses `go.sum` changes.
- **Security raises (#31, #16 §1).** `x/net` 0.51.0 → 0.62.0, `x/crypto` 0.48.0 → 0.59.0 and `quic-go` 0.59.0 → 0.59.1 are compatible released fixes, and the Gin pin is kept. The source record lists each advisory, version and reachability note. Reproduced: govulncheck v1.10.0 (DB updated 2026-12-04) in source mode on the module and in binary mode on the binary built with the pinned toolchain and the Dockerfile's flags found **no vulnerabilities** at symbol, package or module level. No applicable issue is unresolved.
- **Gin production path.** `gin.SetMode(gin.ReleaseMode)` and `gin.New()` with the entry's own recovery middleware, which logs no panic value and re-panics `http.ErrAbortHandler` once a response has started. `SetTrustedProxies(["127.0.0.1"])` and `ForwardedByClientIP = false`. Gin binding (`ShouldBindWith`) with a contract JSON binding and the Gin validator engine. The engine runs on a configured `http.Server`: 5 s header, 10 s read, 10 s write and 60 s idle timeouts, and a 20 s graceful shutdown on SIGTERM. The listener is loopback only. Logs are slog JSON at info level and above. Sources: [Gin 1.12.0 docs](https://gin-gonic.com/en/docs/), [gin.go](https://github.com/gin-gonic/gin/blob/v1.12.0/gin.go), [binding](https://github.com/gin-gonic/gin/blob/v1.12.0/binding/binding.go).
- **Auth and isolation.** Gin middleware checks the bearer: exactly 43 base64url characters in canonical form, SHA-256 digest lookup with expiry on every request, no cache, no last-used write. Every failure path uses `AbortWithStatusJSON`, so the handler chain stops (`internal/api/problems.go`). Organisation routes load the active membership and grants inside the request transaction, and writes reload them after the organisation lock. A hidden or inactive membership returns 404. Bcrypt is cost 12 behind a per-core semaphore, with dummy verification for unknown emails.
- **Data access.** sqlc queries are parameterised. Hand-written SQL (reconciliation, queue inspection, `transaction_timeout`) binds its values.
- **Jobs and files.** The same River pattern as `go/net-http`, in separately owned code: `InsertTx` transactional enqueue, 3 attempts, 125 s timeout and rescue, 25 s soft stop, a 120 s report deadline enforced by both context and `transaction_timeout`, attempt-fenced publication, terminal notification with `JobCompleteTx`, and reconciliation of discarded third reservations. Uploads use `c.MultipartForm()` under `MaxBytesReader`, with signature and declared-type checks, store-before-metadata, and a recheck under the organisation lock. Downloads stream after a length check.
- **Tuning.** All three receipts hold values inside the registered candidates. Every allocation froze the defaults. Pool sizes are within the 32-connection role cap.

## Findings

1. **should-fix, comparability: [#208](https://github.com/TLB-Labs/web-benchmark/issues/208).** All three frozen configurations keep `river-max-workers: 1`. River 0.51.2's default 100 ms `FetchCooldown` ("Throughput is limited by this value", [client.go#L144-L154](https://github.com/riverqueue/river/blob/v0.51.2/client.go#L144-L154)) and the one-job fetch size at one worker ([producer.go#L1047-L1049](https://github.com/riverqueue/river/blob/v0.51.2/producer.go#L1047-L1049)) cap job starts at about 10/s. All 8 confirmation holds per allocation at 175 arrivals/s failed `queue_objective` alone, and all holds at 87.5 arrivals/s passed. Configuration 4 (`river-max-workers: 2`) screened at 350 arrivals/s, but the common-rate tie-break kept it out of the finalists in every Gin allocation. Proposed correction: confirm configuration 4, or register `FetchCooldown`, then re-tune.
2. **should-fix, spec conformance: [#209](https://github.com/TLB-Labs/web-benchmark/issues/209).** The runtime is `debian:trixie-slim` as UID 65532, not the "non-root static Debian 13 runtime" that #31 fixes. The source record does not justify the departure. No throughput effect is expected.
3. **disclosure: engineering judgement on write serialisation.** Every organisation command takes the organisation row lock. The source record states this. List it as a known limitation for single-tenant write concurrency.

## Known limitations (to show with results)

- No login throttling, invitation email or email ownership verification (contract scope).
- Orphaned S3 objects are possible after a failed metadata commit or a lost report attempt, with no automated cleanup.
- Writes are serialised per organisation.
- A terminal report failure can briefly lag River's discard. The reconciler reads the pinned River 0.51.2 job table, so a re-pin must recheck it.
- Gin's CI matrix for v1.12.0 covers Go 1.25 and 1.26, not 1.27 (#7). Compliance and qualification on Go 1.27.4 are the evidence for this combination.
