# Review: symfony/php-fpm

| | |
|---|---|
| Kind | Independent agent review (cited sources) |
| Reviewer | Claude Opus 5.5 (`claude-opus-5-5`). It authored neither the implementation nor its tuning. |
| Date | 2026-12-09 |
| Verdict | **Changes requested.** One blocking finding (#218, shared code). |
| Entry revision | `d1f3dfd` (main). Entry sources are unchanged since the freeze at `6c3b4be`. |
| Profile and rules | `idiomatic-production`, rules revision `1` |
| Frozen receipts | baseline `4162ea26…`, core-scaling `ed067119…`, memory-scaling `ab5a6593…` ([tuning/symfony/php-fpm](../../../tuning/symfony/php-fpm/idiomatic-production/)) |

The manifest's `review.status` stays `pending` and `review.scope` is left out, on the orchestrator's instruction (#207 removes the manifest's self-reference from `reviewedInputSha256`). The Small qualifications retained at `6c3b4be` give `reviewedInputSha256` baseline `612b0cb5…` (qualifying), core-scaling `234d50d8…` (non-qualifying, #202 test artefact) and memory-scaling `6cf5026a…` (qualifying).

This record covers the application source shared with [symfony/frankenphp-worker](../frankenphp-worker/REVIEW.md). Findings on shared code apply to both entries.

## Checked

- **Pins:**
  - `composer.lock` resolves to Symfony 8.2.0 (framework, security, messenger, doctrine-messenger, runtime, validator), Doctrine ORM 3.8.0, DBAL 4.6.0, DoctrineBundle 3.4.2, migrations bundle 4.0.1, Flysystem 3.36.0, the S3 adapter 3.35.3, flysystem-bundle 3.7.1 and AWS SDK PHP 3.411.1. There are no dev packages.
  - The base image is `php:8.5.13-fpm-trixie` by digest, with PHP, pdo_pgsql, PCNTL and OPcache 8.5.13 asserted at build.
  - The build is offline from locked archives.
  - The support window is disclosed. Symfony 8.2 reaches end of maintenance and end of life in 07/2027 ([symfony.com/releases/8.2](https://symfony.com/releases/8.2)).
- **Deployment:**
  - FPM runs `pm=static` with `pm.max_requests=0` (PHP default), `APP_ENV=prod`, `APP_DEBUG=0`, DBAL logging and profiling off, and non-persistent PDO with a 2 s timeout.
  - The OPcache baseline matches the spec, and Symfony preload is on as `www-data` (`config/preload.php` loads the generated container preload).
  - The production cache is warmed at build.
  - One `messenger:consume` worker runs separately. Bookkeeping is Doctrine migrations plus `messenger:setup-transports`, with the declared exclusions.
- **Tenant isolation (shared):**
  - Every DQL and DBAL query is scoped by the path's `organisation_id`, including the repositories, comments, attachments, notifications, reports, Activity log, dashboard, roles, memberships and task-deletion cascades.
  - No Doctrine filter is used, so there are no filter parameters to leak.
  - Object keys are prefixed by organisation, and downloads authorise through scoped rows. One contention defect remains (#219).
- **Auth (shared):**
  - The stateless `access_token` firewall uses a strict header extractor (one header, 43 base64url characters) and a Doctrine token handler.
  - The token is looked up by SHA-256 digest with `expiresAt > now` and no write. Expiry is 24 h, and logout deletes only the current token.
  - bcrypt is cost 12 ([security.yaml](../../../implementations/symfony/config/packages/security.yaml)). `NativePasswordHasher` accepts portable `$2b$` hashes through `password_verify`, and an unknown email costs the same verification.
  - 401 responses carry `WWW-Authenticate: Bearer`.
- **Jobs (shared):**
  - Enqueue happens in the business transaction on the same DBAL connection, so it is transactional. Recipients are fixed under the organisation lock.
  - `DurableAttempts` commits each start before work begins, caps attempts at three including SIGKILLed starts, and fences duplicates with an advisory lock.
  - Report publication checks `attempt_number` under the 120 s deadline.
  - Notification inserts commit together with the acknowledgement. On exhaustion the move to the failure transport and the acknowledgement share one transaction.
  - Messenger runs 5 s keepalive, 1 s sleep, two retries at 2 s, per-queue Doctrine failure transports and no LISTEN/NOTIFY, as the spec fixes. The notification lease is 60 s, not 25 s (#220).
- **Tuning:**
  - Registered values are 1×, 2× and 4× cores with no worker-concurrency stage, which the spec allows.
  - Frozen values are 6, 2 and 6 children. Baseline and memory-scaling reach the 2000 tuning rate with a database-limited upper bracket, disclosed by the sweep. The core-scaling selection is questioned in #206.
- **Evidence:** I compared the source record's claims with the code and the pinned upstream sources. The keepalive defect was confirmed in retained PostgreSQL logs from the sweeps.

## Findings

| # | Severity | Finding | Sources | Issue |
|---|---|---|---|---|
| 1 | **blocking** (correctness, shared) | The report snapshot is `REPEATABLE READ, READ ONLY`. Messenger's SIGALRM keepalive (`--keepalive=5`) runs `UPDATE messenger_messages` on the same DBAL connection inside that transaction. PostgreSQL rejects it and aborts the snapshot, and the attempt fails. Retained logs show this in 38 of 117 Symfony attempts. A report that spans a 5 s alarm on every attempt ends `generation_failed`. | [Worker::keepalive](https://github.com/symfony/messenger/blob/v8.2.0/Worker.php), [Doctrine Connection::keepalive](https://github.com/symfony/doctrine-messenger/blob/v8.2.0/Transport/Connection.php), [PostgreSQL SET TRANSACTION](https://www.postgresql.org/docs/18/sql-set-transaction.html) | [#218](https://github.com/TLB-Labs/web-benchmark/issues/218) |
| 2 | should-fix (tenant isolation and contention, shared) | Write commands take the organisation row lock before checking membership. Any authenticated user can serialise a foreign organisation's writes until the 404. | [WorkContext.php](../../../implementations/symfony/src/Work/WorkContext.php) | [#219](https://github.com/TLB-Labs/web-benchmark/issues/219) |
| 3 | should-fix (spec deviation, shared) | The `notifications` transport uses a 60 s redelivery lease where the spec fixes 25 s. The reason is sound and disclosed, but needs an owner ruling. | [messenger.yaml](../../../implementations/symfony/config/packages/messenger.yaml) | [#220](https://github.com/TLB-Labs/web-benchmark/issues/220) |
| 4 | should-fix (idiomatic, shared) | About 540 lines of transport code (JSON tokenizer, query parser, `Assert\Callback` field tables, URL-matcher override) replace `#[MapRequestPayload]`/`#[MapQueryString]` DTOs. They exist only for invalid-input contract rules. | [Symfony 8.2 request mapping](https://symfony.com/doc/8.2/controller.html#mapping-request-payload) | [#221](https://github.com/TLB-Labs/web-benchmark/issues/221) |
| 5 | should-fix (tuning evidence) | Core-scaling froze 2 children (tuning rate 1000) over 4 children, which confirmed 2000 where 2 children dropped arrivals. An `unresolved` limit sent selection to a common-rate CPU comparison at 500. | [protocol.py `contenders`](../../../platform/src/wb/tuning/protocol.py) | [#206](https://github.com/TLB-Labs/web-benchmark/issues/206) |
| 6 | should-fix (evidence, shared) | The source record says "tuning pending" and omits Messenger's 8.2 `--concurrency` option. It does not disclose the single consumer's strict queue priority, or DBAL paths beyond the Activity log. | [ConsumeMessagesCommand](https://github.com/symfony/messenger/blob/v8.2.0/Command/ConsumeMessagesCommand.php) | [#222](https://github.com/TLB-Labs/web-benchmark/issues/222) |

## Known limitations (disclosed and accepted)

- Failures after an S3 PUT can leave unused objects, with no cleanup. A download occupies an FPM child until it ends.
- There is no login throttling, invitation email or email-ownership check.
- Multipart uses PHP's native parser under contract 1.1.0.
- One Messenger consumer serves all three transports in priority order. Measured job latencies stay within objectives at the frozen rates. See #222 for the missing wording.
- Symfony 8.2 is a non-LTS release supported until 07/2027.
- The 2-child core-scaling configuration could not pass Small qualification while `work.races.numbering-rollback` needed three request slots. #202 fixed the test, so re-qualify.

## Re-review

After #218, #219 and #222 are fixed, #220 and #221 are ruled on, and #206 is settled, re-qualify (and re-tune if #206 or #221 changes performance). Then re-review.
