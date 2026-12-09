# Review: laravel/octane-frankenphp

| | |
|---|---|
| Kind | Independent agent review (cited sources) |
| Reviewer | Claude Opus 5.5 (`claude-opus-5-5`). It authored neither the implementation nor its tuning. |
| Date | 2026-12-09 |
| Verdict | **Changes requested.** One blocking finding (#204, shared code). |
| Entry revision | `d1f3dfd` (main). Entry sources are unchanged since the freeze at `6c3b4be`. |
| Profile and rules | `idiomatic-production`, rules revision `1` |
| Frozen receipts | baseline `044f8731…`, core-scaling `8a4ebde3…`, memory-scaling `02e767d4…` ([tuning/laravel/octane-frankenphp](../../../tuning/laravel/octane-frankenphp/idiomatic-production/)) |

`review.scope` is left out and the status stays `pending` for the reason given in the [PHP-FPM record](../php-fpm/REVIEW.md) (#207). The Small qualifications retained at `6c3b4be` are all qualifying, with `reviewedInputSha256` baseline `aba204df…`, core-scaling `d8d239f5…` and memory-scaling `3b03704d…`.

The shared application source, including tenant isolation, auth, jobs and the Horizon finding, is reviewed in the [PHP-FPM record](../php-fpm/REVIEW.md). This record covers the Octane runtime.

## Checked

- **Pins:**
  - `dunglas/frankenphp:1.14.0-php8.5-trixie` is pinned by linux/amd64 digest. The build asserts PHP 8.5.13 ZTS and `FrankenPHP v1.14.0 PHP 8.5.13 Caddy v2.11.9`.
  - Octane is 2.26.0 from the shared lock. Its package discovery is disabled and the provider is enabled only in the web image's `config/octane.php`, which keeps it out of Horizon.
  - Horizon, bookkeeping and inspection use the PHP-FPM image target (non-ZTS CLI), so the job runtime is identical across both Laravel entries.
- **Process model and settings:**
  - `artisan octane:frankenphp` runs in the foreground as `www-data`, using Octane's published worker stub. Workers and `--max-requests` come from frozen values.
  - Octane's documented default of 500 requests per worker is kept, which satisfies the spec's documented recycling ([StartFrankenPhpCommand](https://github.com/laravel/octane/blob/v2.26.0/src/Commands/StartFrankenPhpCommand.php)).
  - The custom Caddyfile enforces HTTP/1.1, 5 s header and body reads, a 60 s idle timeout, no compression and no Caddy access log (nginx writes it). Its admin API is on a mode-0600 Unix socket.
  - `metrics` stays on because the organisation-switching compliance case reads FrankenPHP's restart and crash counters.
  - It shares the FPM entry's php.ini: the OPcache baseline, JIT off and preload off.
- **Worker-mode request state:**
  - Octane clones the booted application per request and its default listeners flush the auth, request, routing, validation, database and queue state ([Octane 2.26.0 Worker](https://github.com/laravel/octane/blob/v2.26.0/src/Worker.php), [default listeners](https://github.com/laravel/octane/blob/v2.26.0/src/Concerns/ProvidesDefaultConfigurationOptions.php)).
  - The application holds no request data in statics, singletons, `instance()` or `scoped` bindings, or global scopes. The only statics are `RecordResource::$wrap`, which is constant, and a flag local to Horizon.
  - The membership and grants are re-read into request attributes on every request, and the config overrides in `register()` run once per worker.
  - This follows [Octane's dependency-injection guidance](https://laravel.com/docs/13.x/octane#dependency-injection-and-octane). Nothing carries one organisation's state into another's request.
- **Tuning:**
  - The registered worker counts are 1×, 2× and 4× cores within the spec's allowance.
  - Frozen values are 6, 4 and 6 workers with 1 Horizon process. Every sweep was limited by `queue_objective` (#204), so the web worker count was never the binding constraint.

## Findings

| # | Severity | Finding | Sources | Issue |
|---|---|---|---|---|
| 1 | **blocking** (comparability, shared) | The Horizon pool starves `file-deletions` and `reports` and caps the entry at about 20 arrivals/s on any core count. See the [PHP-FPM record](../php-fpm/REVIEW.md#findings). | [RedisQueue::pop](https://github.com/laravel/framework/blob/v13.45.0/src/Illuminate/Queue/RedisQueue.php) | [#204](https://github.com/TLB-Labs/web-benchmark/issues/204) |
| 2 | should-fix (idiomatic, shared) | The JSON duplicate-key pre-parse and raw query parsing exist only for invalid-input contract rules. | — | [#221](https://github.com/TLB-Labs/web-benchmark/issues/221) |
| 3 | should-fix (evidence) | The source record still says "review and tuning are pending". The shared record also has stale statements. | — | [#222](https://github.com/TLB-Labs/web-benchmark/issues/222) |

## Known limitations (disclosed and accepted)

- An attachment or report download occupies a worker until the transfer ends.
- One non-persistent PDO connection is retained per worker across requests, which the spec allows for worker-mode PHP.
- Caddy keeps Go's shipped `TCP_NODELAY` default, and there is no separate Caddy setting for it.
- The shared limitations in the [PHP-FPM record](../php-fpm/REVIEW.md#known-limitations-disclosed-and-accepted) also apply.

## Re-review

Re-review together with laravel/php-fpm after #204 is fixed and the entry is re-tuned and re-qualified.
