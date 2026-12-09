# Review: go/net-http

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
| baseline | `a3bd5d03504057dc5a21afb2042545111e6171e8672af8e60814278a5a593091` |
| core-scaling | `3bbd465d88f8543a8c0a6b9dff1889ae1f15c18ad97aadbbd3a88c475296293f` |
| memory-scaling | `b25e9ac8194771e9a39023c537b32c59455635500d44ca3ad56459f46494e810` |

`review.scope` is deliberately left out of the manifest. The manifest lists its own `entry.yaml` under `sourceFiles`, so these digests change once the review block is edited. The orchestrator is fixing that on the platform side and will fill `scope` after re-qualification.

## What was checked

- **Pins and locks.** Go 1.27.4 (source SHA-256 matches go.dev), pgx 5.13.0, sqlc 1.31.1, goose 3.30.2, validator 10.30.6, River 0.51.2 with `riverpgxv5`, and AWS SDK Go v2 S3 1.117.1 all match the fixed stack in #31. Every proxy ZIP SHA-256 in `entry.yaml` matches the archive downloaded from `proxy.golang.org`. `go build -mod=readonly -pgo=off -trimpath` with the pinned toolchain verifies `go.sum` against `sum.golang.org` and builds cleanly.
- **Build.** The Dockerfile works offline (`GOPROXY=file://`, `GOSUMDB=off`, with sums checked by `go.sum`). It checks `go1.27.4`, regenerates the sqlc code and diffs it against the committed files, builds with `-pgo=off`, and refuses any `go.sum` change. The stock compiler and allocator are used.
- **Serving.** `ServeMux` runs on a configured `http.Server`: 5 s header, 10 s read, 10 s write and 60 s idle timeouts, a 32 KiB header limit, a 20 s graceful shutdown on SIGTERM, and a loopback-only listener. TCP_NODELAY is Go's default ([tcpsock.go](https://github.com/golang/go/blob/go1.27.4/src/net/tcpsock.go)). Logs are slog JSON at info level and above, with no request data and SQLSTATE only.
- **Auth and isolation.** The bearer must be exactly 43 base64url characters in canonical form. Lookup is by SHA-256 digest with `expires_at > now()` on every request, with no cache and no last-used write. Logout deletes only that digest. Every organisation route reads the active membership and grants inside its transaction, and commands re-read them after the organisation lock. A missing or inactive membership returns 404. Uploads check the bearer before parsing multipart. Bcrypt is cost 12, bounded by a cancellation-aware semaphore with one slot per physical core, with a dummy hash for unknown emails.
- **Data access.** sqlc queries are parameterised. The hand-written SQL (River reconciliation, queue inspection and bookkeeping, `transaction_timeout`) binds every value and concatenates only constants. No query interpolates request data into SQL text.
- **Jobs.** `InsertTx` enqueues in the command transaction, so enqueue is transactional. Settings are 3 attempts, 125 s job timeout and rescue age, a 2 s retry delay and a 25 s soft stop. Report attempts carry a 120 s context and a server-side `transaction_timeout` bound to the same deadline. `StartReport` and `FinishReport` fence publication on `attempt_number`. Terminal state, notification and `JobCompleteTx` commit together. An ineligible requester produces `failed` without a retry. A one-second reconciler finishes reports whose third reservation the rescuer discarded. This matches the River behaviour verified in [job_rescuer.go](https://github.com/riverqueue/river/blob/v0.51.2/internal/maintenance/job_rescuer.go).
- **Files.** Uploads use `ParseMultipartForm` under a `MaxBytesReader` (10,065,536 bytes), with signature and declared-type checks. The object is stored before the metadata commits, and membership, visibility and lifecycle are rechecked under the lock. Downloads stream after a length check against the stored metadata.
- **Tuning.** All three receipts hold values inside the registered candidates. Baseline froze `go-max-procs: 6`. Core-scaling and memory-scaling froze the defaults. The pool sizes are within the 32-connection role cap.
- **govulncheck.** govulncheck v1.10.0 (DB updated 2026-12-04) ran in source and binary modes on the binary built with the pinned toolchain and the Dockerfile's flags: no symbol- or package-level vulnerabilities. One module-level result is listed under the findings.

## Findings

1. **should-fix, comparability: [#208](https://github.com/TLB-Labs/web-benchmark/issues/208).** All three frozen configurations keep `river-max-workers: 1`. In River 0.51.2 the default 100 ms `FetchCooldown` limits throughput: "Throughput is limited by this value" ([client.go#L144-L154](https://github.com/riverqueue/river/blob/v0.51.2/client.go#L144-L154)). With one worker, each fetch takes at most one job ([producer.go#L1047-L1049](https://github.com/riverqueue/river/blob/v0.51.2/producer.go#L1047-L1049)), which caps job starts at about 10/s. Every 3-minute confirmation hold at 175 arrivals/s (about 13 jobs/s) failed `queue_objective` alone, and every hold at 87.5 arrivals/s passed. Configuration 4 (`river-max-workers: 2`) screened at 350 arrivals/s, but the common-rate tie-break kept it out of confirmation. The campaign would therefore measure the default fetch cooldown, not the stack. Proposed correction: re-run the finalists including configuration 4, or register `FetchCooldown`, then re-tune.
2. **should-fix, spec conformance: [#209](https://github.com/TLB-Labs/web-benchmark/issues/209).** The runtime is `debian:trixie-slim`, run as UID 65532. #31 fixes a "non-root static Debian 13 runtime", and the #7 research names `distroless/static-debian13:nonroot`. The source record does not justify the departure. No throughput effect is expected. Proposed correction: an owner ruling plus disclosure, or a switch to distroless static.
3. **disclosure: `golang.org/x/crypto` v0.58.0 (required by validator 10.30.6).** govulncheck reports [GO-2026-5932](https://pkg.go.dev/vuln/GO-2026-5932) (`x/crypto/openpgp`, unmaintained) at module level only. The package is not imported or linked (binary mode: no package results), so the issue is not applicable. #31 requires security raises only for Gin. Raising to v0.59.0 is allowed but not needed.
4. **disclosure: engineering judgement on write serialisation.** Every organisation command, including comments and marking notifications read, takes `SELECT … FOR UPDATE` on the organisation row (`internal/api/server.go`, `lockOrganisation`). That serialises all writes inside one tenant. The spec requires narrower locks (project, assignee memberships in ID order, last-Administrator, counter). This choice is correct, and the source record states it ("Commands take row locks on the organisation"). It should be listed as a known limitation because it bounds single-tenant write concurrency. It is not what limited the sweep (see 1).

## Known limitations (to show with results)

- No login throttling, invitation email or email ownership verification (contract scope).
- Orphaned S3 objects are possible after a failed metadata commit or a lost report attempt, with no automated cleanup.
- Writes are serialised per organisation by the organisation row lock.
- A terminal report failure can lag River's discard by up to about a second, until reconciliation runs.
- Directly reading River's `river_job` table ties the reconciler to the pinned River 0.51.2 schema. A re-pin must recheck it.
