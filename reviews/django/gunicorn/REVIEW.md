# Review: django/gunicorn

Independent agent review (cited sources) for #79.

- **Reviewer:** Claude Opus 5.5 (`claude-opus-5-5`). It did not author the implementation or its tuning; Codex agents wrote both.
- **Date:** 2026-12-09
- **Entry revision:** `d1f3dfd2601f8f995df8282a0a31c08c3bb23ed7` (main)
- **Profile:** `idiomatic-production`, rules revision `1`
- **Allocations:** baseline, core-scaling, memory-scaling
- **Verdict:** changes requested. No blocking finding. Four should-fix challenges are open (#212, #227, #229, #230). The entry can pass once each is fixed or the owner rules it a disclosure.

The manifest keeps `status: pending` and has no `scope` for now. The reviewed-input digests must be re-issued after the platform fix in #207, which excludes the manifest from those digests, and after the 36 configurations are re-qualified. The orchestrator then fills `scope` and sets the final status.

## What was checked

| Area | Result |
| --- | --- |
| Pins against the spec's fixed stack | All match: Django 6.1.3, DRF 3.18.3, Gunicorn 27.0.1 `gthread`, psycopg 3.3.9 (binary and pool 3.3.3), Python 3.14.10, Celery and Kombu 5.7.0 on Redis, boto3 and botocore 1.44.17, bcrypt 5.0.0. Every manifest component matches its `requirements.lock` version and hash. All 32 locked wheels appear in `artifacts.toml`. The amd64 digest `080b4f12…` is the current `python:3.14.10-slim-trixie` amd64 manifest, checked against Docker Hub. |
| Build | Multi-stage image on the same digest-pinned base. Offline `uv pip install --require-hashes --no-build --no-index`, `uv pip check`, non-root UID 10001. `PYTHONTZPATH=""` makes Python read the pinned tzdata. The platform runs containers with `--init` (`platform/src/wb/runtime/lifecycle.py:511`), so Gunicorn gets SIGTERM directly. |
| Gunicorn | Foreground `gthread`, 4 threads, no `preload_app`, access log off, JSON error log at info. Keep-alive is 5 s, and nginx's upstream `keepalive_timeout 4s` closes idle connections first, so there is no reuse race. Gunicorn 27.0.1 sets TCP_NODELAY on its listener ([sock.py](https://github.com/benoitc/gunicorn/blob/27.0.1/gunicorn/sock.py)). `control_socket_disable` is a real 27.0.1 setting ([config.py](https://github.com/benoitc/gunicorn/blob/27.0.1/gunicorn/config.py)). |
| Database | Django's documented psycopg pool with `CONN_MAX_AGE=0`. Django supplies the pool's check, sizes are explicit, and there is no overflow ([Django 6.1 pool](https://docs.djangoproject.com/en/6.1/ref/databases/#connection-pool)). `DEBUG=False`, and SQL logging is off. |
| Tenant isolation and auth | Every organisation route resolves the active membership and current grants on each request through `OrganisationAccess`, with no cross-request cache. All ORM and raw queries are organisation-scoped. Visibility applies to work, contributions, activity, dashboard, reports and notifications. Tokens: `token_urlsafe(32)`, only the SHA-256 digest is stored, lookup and expiry are checked per request, there is no last-used write, and logout deletes the token. bcrypt cost 12, accepts `$2b$` and `$2y$`, and runs a dummy check for unknown emails. |
| Jobs | All three enqueue sites use `delay_on_commit`, so a rolled-back command has no job effect. I traced kill → `reject_on_worker_lost` requeue → hard timeout requeue (`task_acks_on_timeout=False`) → PostgreSQL claim counting each start under a row lock → durable terminal failure on the third. The report attempt number, a 120 s monotonic deadline and `transaction_timeout` stop a stale or timed-out attempt from publishing. The terminal notification commits with the state change. Recovery is 135 s visibility plus 1 s restore scans, inside the 180 s limit. |
| Files | A per-request temporary-file upload handler is capped at 10,000,000 bytes. Duplicate or unknown parts give 422. Signature and declared type must match. The object is stored before metadata, and authorisation and lifecycle are rechecked under lock at commit. Downloads stream 128 KiB chunks with stored type, a length check and RFC 8187 `filename*`. |
| Fork safety | The Gunicorn master does not import the app. The Celery parent touches neither the database nor boto3. Celery's Django fixup closes connections and the pool in the children. |
| Frozen tuning | All three receipts load under the platform's `load_receipt` at this commit: seal intact, registration digest equal to the current tuning block, values all registered. Selected values: baseline 2 workers, pool 2; core-scaling 1 worker, pool 4; memory-scaling 2 workers, pool 4. Celery 1 and threads 4 throughout. The best passing tuning rate was 2000 in every allocation. The raw sweep evidence is not in the repo, so I relied on `wb freeze`'s checks of it (#200). |

## Findings

| # | Severity | Finding | Challenge |
| --- | --- | --- | --- |
| 1 | should-fix | **Errors at the request transaction boundary go unlogged and get the wrong status.** `TransactionalView` opens `transaction.atomic()` outside DRF's exception handling. Pool checkout timeouts (`Atomic.__enter__` → `ensure_connection`), commit failures and `on_commit` enqueue failures therefore reach `handler500` as a 500, not the intended 503. Django logs these only on `django.request`, which the settings raise to CRITICAL. A failed `delay_on_commit` also skips later on-commit callbacks. The frozen baseline (pool 2 per 4 threads) makes pool timeouts reachable under load. Sources: [Django 6.1.3 exception handling](https://github.com/django/django/blob/6.1.3/django/core/handlers/exception.py), [Django on-commit](https://docs.djangoproject.com/en/6.1/topics/db/transactions/#performing-actions-after-commit). | [#227](https://github.com/TLB-Labs/web-benchmark/issues/227) |
| 2 | should-fix | **A non-JSON transition body over 2.5 MB returns 500.** `transition_action` reads `request.body`, which raises `RequestDataTooBig` above `DATA_UPLOAD_MAX_MEMORY_SIZE`. nginx admits about 10 MB, and the contract expects 415 or 403. Sources: [Django 6.1.3 request.py](https://github.com/django/django/blob/6.1.3/django/http/request.py), `contract/behaviour.md` "Validation and error precedence". | [#228](https://github.com/TLB-Labs/web-benchmark/issues/228) |
| 3 | should-fix | **boto3 clients are created lazily with `functools.cache` from Gunicorn request threads**, through boto3's default Session, which is documented as not thread-safe. The race is low-likelihood and only on cold-process first use. Source: [boto3 1.44.17 multithreading](https://boto3.amazonaws.com/v1/documentation/api/1.44.17/guide/clients.html#multithreading-or-multiprocessing-with-clients). | [#229](https://github.com/TLB-Labs/web-benchmark/issues/229) |
| 4 | should-fix | **The source record is stale and incomplete.** It still says tuning and review are pending, omits the frozen values, and lacks the disclosures listed under Known limitations below. | [#230](https://github.com/TLB-Labs/web-benchmark/issues/230) |
| 5 | should-fix (cross-entry ruling) | **Every write takes `FOR UPDATE` on the organisation row**, including notification mark-read. Within an organisation this serialises all writes and blocks the foreign-key checks of worker inserts. Correctness is unaffected, and the lock is disclosed. | [#212](https://github.com/TLB-Labs/web-benchmark/issues/212) |

## Known limitations

These are accepted or to be disclosed; their wording is tracked in #230.

- **Lost enqueue.** A crash or broker failure between PostgreSQL commit and Celery publication loses the job. This is already disclosed. With finding 1 unfixed, it also returns an unlogged 500 for a command that committed.
- **Redelivery before start.** Kombu's Redis visibility timeout runs from delivery, not from task start. A delayed retry, or a message queued in prefork behind a long report, can be redelivered and use up one of the three attempts. The attempt guard prevents a double publish. Source: [Kombu 5.7.0 Redis transport](https://github.com/celery/kombu/blob/v5.7.0/kombu/transport/redis.py).
- **A new connection per job.** Celery's Django fixup closes the psycopg pool after every task under prefork, so each job attempt opens a new PostgreSQL connection. Source: [Celery 5.7.0 Django fixup](https://github.com/celery/celery/blob/v5.7.0/celery/fixups/django.py).
- **Downloads hold a connection.** Django returns the pooled connection at `request_finished`, so a streamed download holds one for the whole transfer.
- **Narrow tuning range.** Web candidates stop at 4 processes on 6 cores and 3 on 2 cores. Gunicorn's own starting formula is (2 × cores) + 1 ([Gunicorn 27.0.1 design](https://github.com/benoitc/gunicorn/blob/27.0.1/docs/content/design.md#how-many-workers)). The limit is the entry's own 26-connection cap. The sweeps found no gain from 2 to 4 workers.
- **Unused objects.** Interrupted uploads, failed metadata commits and superseded report attempts can leave objects nobody references, with no automated cleanup. This is disclosed and allowed by the spec.
- **Interrupted downloads linger.** `ObjectStream` ends normally after a mid-stream S3 error. Gunicorn then keeps the connection for its 5 s keep-alive, so nginx sees the incomplete transfer late. This is a minor note with no challenge filed.
