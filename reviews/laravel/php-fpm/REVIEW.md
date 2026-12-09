# Review: laravel/php-fpm

| | |
|---|---|
| Kind | Independent agent review (cited sources) |
| Reviewer | Claude Opus 5.5 (`claude-opus-5-5`). It authored neither the implementation nor its tuning. |
| Date | 2026-12-09 |
| Verdict | **Changes requested.** One blocking finding (#204). |
| Entry revision | `d1f3dfd` (main). The entry's sources are unchanged since the freeze at `6c3b4be`, because #203 touched only `compliance/`. |
| Profile and rules | `idiomatic-production`, rules revision `1` |
| Frozen receipts | baseline `166b51fe…`, core-scaling `6bba73a5…`, memory-scaling `d2fe4f85…` ([tuning/laravel/php-fpm](../../../tuning/laravel/php-fpm/idiomatic-production/)) |

The manifest's `review.status` stays `pending` and `review.scope` is left out, on the orchestrator's instruction. `reviewedInputSha256` hashes `sourceFiles`, and that list contains this `entry.yaml`. A digest written into the review block would therefore change the digest it names. #207 removes that self-reference, and the scope is filled after re-qualification. The Small qualifications retained at `6c3b4be` give `reviewedInputSha256` baseline `5455bde1…` (qualifying), core-scaling `d24fc992…` (non-qualifying, #202 test artefact) and memory-scaling `fceaaeb0…` (qualifying).

This record covers the application source shared with [laravel/octane-frankenphp](../octane-frankenphp/REVIEW.md). Findings on shared code apply to both entries.

## Checked

- **Pins:**
  - `composer.lock` resolves to Laravel 13.45.0, Sanctum 4.5.0, Horizon 5.52.0, Octane 2.26.0, Flysystem 3.36.0, its S3 adapter 3.35.3 and AWS SDK PHP 3.411.1. There are no dev packages, and the platform pin is PHP 8.5.13.
  - The base image is `php:8.5.13-fpm-trixie` by linux/amd64 digest. The Dockerfile asserts PHP, pdo_pgsql and OPcache 8.5.13, PCNTL and phpredis 6.3.0 at build time.
  - The build is offline from SHA-256-locked Composer archives and Debian packages ([artifacts.toml](../../../implementations/laravel/entries/php-fpm/artifacts.toml)), all matching the spec's fixed stack.
- **Deployment and process model:**
  - FPM runs `pm=static` with `max_children` from the frozen value and `pm.max_requests=0`, which is PHP's shipped default ([www.conf.in](https://github.com/php/php-src/blob/php-8.5.13/sapi/fpm/www.conf.in)). It uses `clear_env` and an explicit env list, a loopback FastCGI listen and SIGQUIT.
  - The OPcache baseline matches the spec: 256 MiB, 32 MiB interned strings, 32,531 files, timestamps off, realpath 4096 KiB and 600 s. JIT and preload are off, as the spec fixes for Laravel.
  - PDO is non-persistent with a 2 s connect timeout ([config/database.php](../../../implementations/laravel/config/database.php)). `artisan optimize` runs at build.
  - Logs: nginx writes the access log; Monolog runs at info and above.
  - Horizon runs as a separate foreground worker. Bookkeeping is limited to the declared `migrations` and `failed_jobs`.
- **Tenant isolation (shared):**
  - `ResolveOrganisation` reads the active membership from the path before any controller or lock runs.
  - Every read and write goes through organisation-scoped Eloquent scopes (`visibleTo`, `forRequester`, `forRecipient`) and `findOrFail`. There is no implicit route-model binding or unscoped `find()`.
  - Object keys are prefixed by organisation, and downloads authorise through scoped metadata.
- **Auth (shared):**
  - Tokens are 32 random bytes in base64url, looked up by SHA-256 digest on every request with a strict bearer regex. `sanctum.last_used_at=false` is honoured ([SanctumServiceProvider](https://github.com/laravel/sanctum/blob/v4.5.0/src/SanctumServiceProvider.php)), the 24 h expiry is enforced, and logout deletes only the current token.
  - Unknown emails are checked against a cost-12 dummy hash. Portable `$2b$12$` hashes are rewritten to `$2y$` before `Hash::check`.
- **Jobs (shared):**
  - Dispatch happens after commit, and recipients are fixed under the organisation lock with the actor and inactive members excluded.
  - Notification writes are idempotent through `ON CONFLICT DO NOTHING`.
  - Redis counts started attempts, including hard kills, and the job fails after three ([Worker::markJobAsFailedIfAlreadyExceedsMaxAttempts](https://github.com/laravel/framework/blob/v13.45.0/src/Illuminate/Queue/Worker.php)).
  - The report attempt guard is one atomic `UPDATE … attempt_number`. Publication locks the row, checks the attempt and stops at a monotonic 120 s deadline under `transaction_timeout`. The timeouts are ordered 120 s < 125 s < 135 s.
  - The failure ledger is written before the reservation is removed.
- **Tuning:**
  - All registered values are within the spec's allowances: web 1×, 2× and 4× cores; Horizon 1 or 2; 12 or fewer configurations per allocation.
  - Frozen values are 6, 2 and 6 children with 1 Horizon process. All three sweeps were limited by `queue_objective`, not by HTTP, as explained under #204.
- **Evidence:** I compared the source record's claims with the code and with the pinned upstream sources linked below. The retained roster-4 sweep evidence on the benchmark host was used for the queue finding.

## Findings

| # | Severity | Finding | Sources | Issue |
|---|---|---|---|---|
| 1 | **blocking** (comparability) | One Horizon pool serves `notifications`, `file-deletions` and `reports`. With `block_for=1` the worker blocks on `notifications` and reaches the other queues only after a full second with no notification, so file deletions and reports starve. A long report also holds the only consumer. The cap is about 40 arrivals/s on any core count, with every configuration frozen at 19.5–21.9/s, about 10× below every other entry. | [RedisQueue::pop L529-551](https://github.com/laravel/framework/blob/v13.45.0/src/Illuminate/Queue/RedisQueue.php), [Worker::getNextJob](https://github.com/laravel/framework/blob/v13.45.0/src/Illuminate/Queue/Worker.php), [Horizon supervisors](https://laravel.com/docs/13.x/horizon#supervisors) | [#204](https://github.com/TLB-Labs/web-benchmark/issues/204) |
| 2 | should-fix (idiomatic) | A transport pre-parse rejects duplicate JSON keys and parses raw query strings to meet invalid-input contract rules. The owner's 2026-12-03 ruling favours framework defaults for invalid input. | [JsonBody.php](../../../implementations/laravel/app/Support/JsonBody.php), [QueryParameters.php](../../../implementations/laravel/app/Support/QueryParameters.php) | [#221](https://github.com/TLB-Labs/web-benchmark/issues/221) |
| 3 | should-fix (evidence) | The source record has stale statements: contract "1.0.0", the "planned" Octane entry, "review and tuning pending", and "Future …" locking notes. The `block_for` settings are presented as neutral. `env('WB_BUSINESS_NOW')` is read per request after config caching and is not disclosed. | [Laravel 13 configuration caching](https://laravel.com/docs/13.x/configuration#configuration-caching) | [#222](https://github.com/TLB-Labs/web-benchmark/issues/222) |
| 4 | disclosure | Report keyset paging re-runs the full closed-work join and sort for each 2,000-row page, so cost grows quadratically with report size. It is not what limits current reports (#204), but disclose it or use a server-side cursor. | [ReportCsv.php](../../../implementations/laravel/app/Support/ReportCsv.php) | — |

## Known limitations (disclosed and accepted)

- A web process lost between commit and Redis enqueue can lose a job, and a lost report enqueue leaves the report `queued`.
- Failures after an S3 PUT can leave unused objects, with no cleanup.
- An attachment or report download occupies an FPM child until the transfer ends.
- There is no login throttling, invitation email or email-ownership check, as the spec allows.
- Multipart uses PHP's native parser under contract 1.1.0. The delivered basename is validated, and repeated parts keep the last value.
- The 2-child core-scaling configuration could not pass Small qualification while `work.races.numbering-rollback` needed three request slots. #202 fixed the test, so re-qualify.

## Re-review

After #204 and #222 are resolved (and #221 if accepted), re-tune and re-qualify, then re-review the changed queue configuration and source record.
