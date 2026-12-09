# Review: symfony/frankenphp-worker

| | |
|---|---|
| Kind | Independent agent review (cited sources) |
| Reviewer | Claude Opus 5.5 (`claude-opus-5-5`). It authored neither the implementation nor its tuning. |
| Date | 2026-12-09 |
| Verdict | **Changes requested.** One blocking finding (#218, shared code). |
| Entry revision | `d1f3dfd` (main). Entry sources are unchanged since the freeze at `6c3b4be`. |
| Profile and rules | `idiomatic-production`, rules revision `1` |
| Frozen receipts | baseline `b2642272…`, core-scaling `61e2aef5…`, memory-scaling `d5e7cd18…` ([tuning/symfony/frankenphp-worker](../../../tuning/symfony/frankenphp-worker/idiomatic-production/)) |

`review.scope` is left out and the status stays `pending` for the reason given in the [PHP-FPM record](../php-fpm/REVIEW.md) (#207). The Small qualifications retained at `6c3b4be` give `reviewedInputSha256` baseline `f6e8e261…` (qualifying), core-scaling `d3c79aa7…` (non-qualifying, #202 test artefact) and memory-scaling `253af0e7…` (qualifying).

The shared application source, including tenant isolation, auth and jobs, is reviewed in the [PHP-FPM record](../php-fpm/REVIEW.md). This record covers the FrankenPHP worker runtime.

## Checked

- **Pins:**
  - `dunglas/frankenphp:1.14.0-php8.5-trixie` is pinned by digest. The build asserts PHP 8.5.13 ZTS and `FrankenPHP v1.14.0 PHP 8.5.13 Caddy v2.11.9`.
  - `symfony/runtime` is 8.2.0.
  - Messenger, bookkeeping and inspection use the PHP-FPM image target, so the job runtime is identical across both Symfony entries.
- **Process model and settings:**
  - `frankenphp run` uses a custom Caddyfile: `worker /app/public/index.php {$FRANKENPHP_WORKERS}`, HTTP/1.1, 5 s header and body reads, a 60 s idle timeout, an admin API on a mode-0600 socket, no compression and no Caddy access log.
  - It shares the FPM entry's php.ini: the OPcache baseline, JIT off and preload on.
  - The container runs as `www-data`.
- **Worker-mode request state:**
  - Symfony Runtime's `FrankenPhpWorkerRunner` builds a fresh `Request` per loop ([FrankenPhpWorkerRunner](https://github.com/symfony/runtime/blob/v8.2.0/Runner/FrankenPhpWorkerRunner.php)).
  - On each later request, `Kernel::boot()` calls `services_resetter` ([Kernel.php L67-78](https://github.com/symfony/http-kernel/blob/v8.2.0/Kernel.php)). That resets the security token storage, which is tagged `kernel.reset` ([security.php](https://github.com/symfony/security-bundle/blob/v8.2.0/Resources/config/security.php)), and the Doctrine registry, which clears an open EntityManager or replaces a closed one ([DoctrineBundle 3.4.2 Registry](https://github.com/doctrine/DoctrineBundle/blob/3.4.2/src/Registry.php)).
  - Application services are `readonly` with no static caches, and `ObjectDownload` restores the `default_charset` it changes.
  - No Doctrine filter is used, so the PHP research's filter-parameter leak cannot occur.
  - The membership and grants are re-read on every request. Nothing carries one organisation's state into another's request.
- **Tuning:**
  - Registered worker threads are 1×, 2× and 4× cores. Frozen values are 6, 2 and 6 threads, with `frankenphp-loop-max: 0` (#205).
  - All three allocations show a database-limited upper bracket, disclosed by the sweep. The selection matches the sweep evidence.

## Findings

| # | Severity | Finding | Sources | Issue |
|---|---|---|---|---|
| 1 | **blocking** (correctness, shared) | Messenger keepalive aborts read-only report snapshots. See the [PHP-FPM record](../php-fpm/REVIEW.md#findings). | [Worker::keepalive](https://github.com/symfony/messenger/blob/v8.2.0/Worker.php) | [#218](https://github.com/TLB-Labs/web-benchmark/issues/218) |
| 2 | should-fix (comparability) | `FRANKENPHP_LOOP_MAX=0` disables Symfony Runtime's documented 500-request worker recycling. The spec keeps documented recycling enabled, and laravel/octane-frankenphp keeps its 500. | [SymfonyRuntime.php L47-48, L169-174](https://github.com/symfony/runtime/blob/v8.2.0/SymfonyRuntime.php), [#16](https://github.com/TLB-Labs/web-benchmark/issues/16) | [#205](https://github.com/TLB-Labs/web-benchmark/issues/205) |
| 3 | should-fix (shared) | Write commands lock the organisation row before checking membership. | [WorkContext.php](../../../implementations/symfony/src/Work/WorkContext.php) | [#219](https://github.com/TLB-Labs/web-benchmark/issues/219) |
| 4 | should-fix (shared) | The notification lease is 60 s against the spec's 25 s and needs an owner ruling. | [messenger.yaml](../../../implementations/symfony/config/packages/messenger.yaml) | [#220](https://github.com/TLB-Labs/web-benchmark/issues/220) |
| 5 | should-fix (idiomatic, shared) | Hand-rolled input handling replaces `#[MapRequestPayload]`/`#[MapQueryString]` for invalid-input contract rules. | [Symfony 8.2 request mapping](https://symfony.com/doc/8.2/controller.html#mapping-request-payload) | [#221](https://github.com/TLB-Labs/web-benchmark/issues/221) |
| 6 | should-fix (evidence) | The source record says "tuning pending", and the shared record has gaps. | — | [#222](https://github.com/TLB-Labs/web-benchmark/issues/222) |

## Known limitations (disclosed and accepted)

- A download occupies a worker thread until it ends.
- One non-persistent PDO connection is retained per worker thread, which the spec allows for worker-mode PHP.
- Caddy keeps Go's shipped `TCP_NODELAY` default.
- The 2-thread core-scaling configuration could not pass Small qualification while `work.races.numbering-rollback` needed three request slots. #202 fixed the test, so re-qualify.
- The shared limitations in the [PHP-FPM record](../php-fpm/REVIEW.md#known-limitations-disclosed-and-accepted) also apply.

## Re-review

After #218 and #205 are fixed (with re-tuning, since recycling affects performance), and the shared should-fix items are resolved or ruled on, re-qualify and re-review.
