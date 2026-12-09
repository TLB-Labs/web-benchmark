# Review: fastapi/uvicorn

Independent agent review (cited sources) for #79.

- **Reviewer:** Claude Opus 5.5 (`claude-opus-5-5`). It did not author the implementation or its tuning; Codex agents wrote both.
- **Date:** 2026-12-09
- **Entry revision:** `d1f3dfd2601f8f995df8282a0a31c08c3bb23ed7` (main)
- **Profile:** `idiomatic-production`, rules revision `1`
- **Allocations:** baseline, core-scaling, memory-scaling
- **Verdict:** changes requested. There is one blocking finding (#225), which affects performance, so a fix means re-tuning. Four should-fix challenges are also open (#212, #226, #229, #230).

The manifest keeps `status: pending` and has no `scope` for now. The reviewed-input digests must be re-issued after the platform fix in #207, which excludes the manifest from those digests, and after the 36 configurations are re-qualified. The orchestrator then fills `scope` and sets the final status.

## What was checked

| Area | Result |
| --- | --- |
| Pins against the spec's fixed stack | All match: FastAPI 0.165.0 (Starlette 1.10.0), Pydantic 2.14.4, SQLModel 0.0.50, SQLAlchemy 2.1.9, Alembic 1.20.1, psycopg 3.3.9 (binary), Uvicorn 0.55.0, Python 3.14.10, Celery and Kombu 5.7.0 on Redis, boto3 and botocore 1.44.17, python-multipart 0.0.34. Every manifest component matches its `requirements.lock` version and hash. All 44 locked wheels appear in `artifacts.toml`. Same verified `python:3.14.10-slim-trixie` amd64 digest as Django. |
| Build | Offline, hash-locked uv install with no source builds, `uv pip check`, non-root UID 10001, pinned tzdata. The platform runs containers with `--init`. |
| #198 (engine created in the lifespan) | Correct. Uvicorn 0.55.0 starts workers with the `spawn` method ([_subprocess.py](https://github.com/Kludex/uvicorn/blob/0.55.0/uvicorn/_subprocess.py)), so each worker imports the app and runs the lifespan before serving. `RequestContext` and `PathSegments` pass the lifespan scope through. The `lru_cache` is therefore filled before any threadpool request can race on it, and `dispose()` runs on shutdown. In the Celery worker, the parent never calls `engine()`. Each forked child builds its own one-connection pool on its first task in a single thread, so no pool is shared across fork ([SQLAlchemy 2.1.9 pooling](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/doc/build/core/pooling.rst)). The pool settings follow FastAPI's template: QueuePool with `pool_pre_ping`, no overflow, a 3 s pool timeout and a 2 s connect timeout. |
| Uvicorn | `uvicorn.run(workers=N)` is equivalent to `fastapi run --workers N`. Access log off, `proxy_headers` off, 5 s keep-alive with nginx's upstream `keepalive_timeout 4s` closing first, 25 s graceful shutdown. asyncio sets TCP_NODELAY on its transports. The HTTP protocol and loop are finding 1. |
| Event loop | Handlers, the database and auth dependencies are synchronous and run in the threadpool. bcrypt runs in a worker thread after the connection is released. The async raw-body and multipart dependencies only await I/O, and Starlette moves spooled-file I/O to threads. |
| Tenant isolation and auth | Every organisation route resolves `OrganisationAccess`: active membership and current grants on each request, no caches. All queries are organisation-scoped. Missing, foreign, invisible and inactive targets all return 404. Tokens: `token_urlsafe(32)` with a canonical 43-character match, only the SHA-256 digest is stored, lookup and expiry are checked per request, there is no last-used write, and logout deletes by token ID. GETs run in read-only REPEATABLE READ; writes run in READ COMMITTED with explicit commits. |
| Jobs | Enqueue happens only after `db.commit()`. The job row is locked and each start is persisted before work. I traced a third hard kill → requeue → durable terminal failure. The 120 s soft limit, 125 s hard limit, 135 s visibility and monotonic deadline line up, and `transaction_timeout` applies inside the transaction. Only the current attempt (counted starts plus `reports.attempt_number`) can publish, and the terminal notification commits with the state change. Idempotency-Key handling is serialised by the organisation lock, with replay and conflict as specified. |
| Files | Auth and `contribute` are checked before parsing. Part, field and file limits apply; 0 bytes gives 422 and over 10,000,000 bytes gives 413. Signature and declared type must match. The object is stored before metadata, and authorisation and lifecycle are rechecked under lock. Downloads use the stored type, a length check, RFC 8187 `filename*`, and close the body in `finally`. |
| Frozen tuning | All three receipts load under the platform's `load_receipt` at this commit, with seal, registration and registered values intact. Selected values: baseline 2 workers, core-scaling 1 worker, memory-scaling 2 workers; pool 4, overflow 0 and Celery 1 throughout. Best passing tuning rates were 2500, 2000 and 2500. These sweeps ran after #198 (#200). |

## Findings

| # | Severity | Finding | Challenge |
| --- | --- | --- | --- |
| 1 | **blocking** (comparability) | **Uvicorn runs its pure-Python minimal install**: `http="h11"`, `loop="asyncio"`, with no httptools or uvloop locked. FastAPI 0.165.0's documented production install is `fastapi[standard]`, which includes `uvicorn[standard]` "with uvloop … the big concurrency performance boost". CPython 3.14 wheels exist for both. `SOURCE.md` gives no reason for the departure, and the frozen rates were measured on it. Sources: [FastAPI 0.165.0 pyproject](https://github.com/fastapi/fastapi/blob/0.165.0/pyproject.toml), [FastAPI manual deployment](https://github.com/fastapi/fastapi/blob/0.165.0/docs/en/docs/deployment/manually.md), [Uvicorn 0.55.0 extras](https://github.com/Kludex/uvicorn/blob/0.55.0/pyproject.toml). | [#225](https://github.com/TLB-Labs/web-benchmark/issues/225) |
| 2 | should-fix | **Uploads hold a pooled connection idle in a transaction while the multipart body is parsed.** The access dependency's queries open the Session transaction, and it is only rolled back after parsing. With pool 4 and no overflow, concurrent uploads can starve the process's other requests. Source: [SQLAlchemy 2.1.9 session transactions](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/doc/build/orm/session_transaction.rst). | [#226](https://github.com/TLB-Labs/web-benchmark/issues/226) |
| 3 | should-fix | **boto3 clients are created lazily with `functools.cache` from threadpool threads.** This is the same first-call race #198 fixed for the engine, and it uses boto3's non-thread-safe default Session. Three keyword variants also create three clients per process. Source: [boto3 1.44.17 multithreading](https://boto3.amazonaws.com/v1/documentation/api/1.44.17/guide/clients.html#multithreading-or-multiprocessing-with-clients). | [#229](https://github.com/TLB-Labs/web-benchmark/issues/229) |
| 4 | should-fix | **The source record is stale and incomplete.** It still says review and tuning are pending, records only the initial sizes rather than the frozen values, and lacks the disclosures listed under Known limitations below. | [#230](https://github.com/TLB-Labs/web-benchmark/issues/230) |
| 5 | should-fix (cross-entry ruling) | **Every write takes `FOR UPDATE` on the organisation row** through `lock_access`; mark-read is the exception. Within an organisation this serialises all writes and blocks the foreign-key checks of worker inserts. Correctness is unaffected, and the lock is disclosed. | [#212](https://github.com/TLB-Labs/web-benchmark/issues/212) |

## Known limitations

These are accepted or to be disclosed; their wording is tracked in #230.

- **Committed command reported as failed.** A broker failure after commit loses the job; this is already disclosed. It also returns 503, or 504 at nginx's 5 s read timeout, for a command that did commit, so a client retry can duplicate the command.
- **Redelivery before start.** Kombu's Redis visibility timeout runs from delivery, not from task start. A delayed retry, or a message queued behind a long report, can be redelivered and use up one of the three attempts. The guard prevents a double publish.
- **Internal Starlette class.** The multipart completeness check subclasses Starlette's undocumented `MultiPartParser` to use python-multipart's public `on_end` callback. It works on the pinned versions, but every Starlette re-pin must re-verify it.
- **Narrow tuning range.** Web candidates stop at 4 Uvicorn processes on 6 cores, a limit set by the entry's own 24-connection cap.
- **Unused objects.** Interrupted uploads, failed metadata commits and superseded report attempts can leave objects nobody references, with no automated cleanup. This is disclosed and allowed by the spec.
