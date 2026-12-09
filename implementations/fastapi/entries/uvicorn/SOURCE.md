# FastAPI 0.165.0 on Uvicorn 0.55.0

This entry implements all 50 operations of contract 1.2.0, including
collaboration, activity records, the dashboard and Celery workers for
notifications, file deletion and reports. This revision addresses the independent
review findings for FastAPI (#212, #225, #226, #229 and #230).
[Independent review](../../../../reviews/fastapi/uvicorn/REVIEW.md), [Implementation tickets #67–69](https://github.com/TLB-Labs/web-benchmark/issues/69),
[fixed stacks and runtime contract](https://github.com/TLB-Labs/web-benchmark/issues/31#issuecomment-7372619105).

## Registered tuning candidates

The web stage varies Uvicorn's `workers` and the database stage varies
SQLAlchemy's QueuePool `pool_size` per web process. The pool has zero
`max_overflow`. The worker stage varies Celery prefork `--concurrency`
from one to two. Each child has a one-connection pool and each inspection
opens one connection. The worst carried combination is 4 × (5 + 0) + 2 + 1
= 23 sessions under all allocations. The 24-session role cap also allows
the immediate drain inspection to overlap a periodic queue sample.
This cap limits the web stage to four workers on six cores. The previous
sweeps showed no throughput gain from two to four workers. The application
cgroup includes web, workers and nginx.
[Uvicorn 0.55.0 workers](https://github.com/Kludex/uvicorn/blob/0.55.0/uvicorn/config.py) ·
[SQLAlchemy 2.1.9 pool sizing and overflow](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/doc/build/core/pooling.rst) ·
[Celery 5.7.0 worker concurrency](https://docs.celeryq.dev/en/v5.7.0/userguide/workers.html#concurrency)

The previous build froze two Uvicorn workers at baseline, one at
core-scaling, and two at memory-scaling. All three used four connections
per web worker, zero overflow and one Celery child. Those receipts were
retired when the build key changed. The revised build awaits the batch
re-tune. [Prior frozen selections](../../../../reviews/fastapi/uvicorn/REVIEW.md)

## Serving and build

- FastAPI's published 0.165.0 release runs regular synchronous path operations
  and dependencies. The request-scoped SQLModel Session uses FastAPI's
  function-scoped yield dependency for cleanup before the response is sent.
  A small asynchronous dependency acquires raw body bytes over ASGI. The
  synchronous path operation checks visibility and permission before applying
  strict Pydantic models. The contract supplies OpenAPI and documentation.
  [FastAPI release](https://pypi.org/project/fastapi/0.165.0/), [FastAPI SQL databases tutorial](https://github.com/fastapi/fastapi/blob/0.165.0/docs/en/docs/tutorial/sql-databases.md), [yield dependencies](https://github.com/fastapi/fastapi/blob/0.165.0/docs/en/docs/tutorial/dependencies/dependencies-with-yield.md), [Pydantic 2.14.4 strict mode](https://github.com/pydantic/pydantic/blob/v2.14.4/docs/concepts/strict_mode.md).
- One Uvicorn supervisor runs worker processes on the platform's loopback
  upstream. Uvicorn's automatic selection loads uvloop 0.24.0 and httptools
  0.9.0, the event loop and HTTP parser provided by FastAPI's documented
  `fastapi[standard]` deployment. The entry pins these server dependencies
  individually. The contract needs HTTP and multipart parsing. WebSockets
  are disabled, and the entry has no use for the CLI, templates, email
  validation or optional development dependencies. Keep-alive is five
  seconds and graceful shutdown on SIGTERM has a 25-second timeout.
  uvloop enables `TCP_NODELAY` on accepted TCP connections.
  The shared nginx instance owns access logging. Synchronous stdlib operational JSON always uses
  metadata fields and includes a valid nginx request ID when available.
  Exception strings, arguments and tracebacks are excluded from this output
  because they may include connection details or request data.
  [FastAPI manual deployment](https://github.com/fastapi/fastapi/blob/0.165.0/docs/en/docs/deployment/manually.md), [Uvicorn standard dependencies](https://github.com/Kludex/uvicorn/blob/0.55.0/pyproject.toml), [Uvicorn 0.55.0 release and process changes](https://github.com/Kludex/uvicorn/releases/tag/0.55.0), [Uvicorn configuration](https://github.com/Kludex/uvicorn/blob/0.55.0/uvicorn/config.py), [uvloop 0.24.0 TCP transports](https://github.com/MagicStack/uvloop/blob/v0.24.0/uvloop/handles/tcp.pyx#L86-L113), [logging](https://github.com/python/cpython/blob/v3.14.10/Doc/library/logging.rst).
- The production image uses the digest-pinned Linux amd64 official
  Python 3.14.10 slim-trixie base and runs as UID/GID 10001. uv 0.13.12 installs
  the hash-locked binary wheels from the verified build inputs, offline,
  with bytecode compilation. psycopg's binary distribution carries libpq.
  The normative IANA 2026f inventory is staged from the contract and
  verified by SHA-256. PYTHONTZPATH is empty so the pinned tzdata wheel
  supplies zone rules. [Python 3.14.10 release](https://www.python.org/downloads/release/python-31410/), [uv 0.13.12 Docker guide](https://github.com/astral-sh/uv/blob/0.13.12/docs/guides/integration/docker.md), [psycopg 3.3.9 installation](https://github.com/psycopg/psycopg/blob/3.3.9/docs/basic/install.rst), [IANA 2026f distribution](https://data.iana.org/time-zones/releases/tzdata2026f.tar.gz).
- Liveness checks the running listener. Readiness checks PostgreSQL with a
  read-only query, the platform S3 bucket with a signed HEAD and Redis with
  PING. The S3 health client makes one attempt with one-second connect and
  read limits. [botocore 1.44.17 configuration](https://github.com/boto/botocore/blob/1.44.17/botocore/config.py).

## Persistence and settings

- SQLModel 0.0.50 supplies the models and Session. SQLAlchemy 2.1.9 uses
  synchronous psycopg 3.3.9 connections with QueuePool pre-ping,
  no overflow, a 3-second pool wait and a 2-second connection timeout.
  FastAPI's lifespan creates one engine per Uvicorn worker before it serves
  requests and disposes the pool on shutdown. SQLAlchemy still opens
  connections on demand. This avoids duplicate pools from concurrent first
  calls to the cached engine factory (#197).
  The Celery child has one pooled connection with the same pre-ping and
  timeout settings.
  Queue inspection opens a separate short-lived connection. [FastAPI lifespan](https://fastapi.tiangolo.com/advanced/events/#lifespan), [SQLModel release](https://pypi.org/project/sqlmodel/0.0.50/), [FastAPI template engine](https://github.com/fastapi/full-stack-fastapi-template/blob/f8c6c147b12bb1c4d3253cc1b06f8b5ef81b10dd/backend/app/core/db.py), [SQLAlchemy 2.1.9 pool behavior](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/doc/build/core/pooling.rst).
- Mappings use a single bigint identity key, precision-six timestamps and
  composite foreign keys where a relationship must stay in its Organisation.
  Membership's Role join matches both columns and annotates only the role ID
  as the foreign column for assignment. The platform applies the canonical
  schema. The one-shot Alembic 1.20.1 upgrade records the canonical baseline
  and creates the declared job-attempt table using the preparation credentials. The serving role
  receives only the platform's runtime database URL. [ORM schema prototype](https://github.com/TLB-Labs/web-benchmark/issues/28), [SQLAlchemy 2.1.9 custom relationship joins](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/doc/build/orm/join_conditions.rst), [Alembic 1.20.1 stamp](https://github.com/sqlalchemy/alembic/blob/rel_1_20_1/alembic/command.py).
- Writes use PostgreSQL read committed transactions. Directory mutations
  take `FOR UPDATE` on the Organisation row and re-read the acting Membership
  and grants after locking. Membership updates also lock the target Membership
  for the unfinished-work guard. Invitation creation and registration
  take an email-keyed transaction advisory lock before Organisation locks,
  over multiple Organisations in ID order when activating invitations.
  An advisory hash collision can make unrelated emails wait. State,
  versions and activity records commit together. GETs use read-only repeatable
  read transactions so access checks, counts and page items share a snapshot.
  [PostgreSQL 18 locking](https://www.postgresql.org/docs/18/explicit-locking.html), [PostgreSQL 18 transaction isolation](https://www.postgresql.org/docs/18/transaction-iso.html), [SQLAlchemy psycopg dialect settings](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/lib/sqlalchemy/dialects/postgresql/psycopg.py).

## Contract adapters

- Authentication uses a FastAPI dependency and an application token repository
  with canonical SHA-256 digest lookup on each request. Python's secrets
  module issues the 32-byte bearer. Tokens expire after 24 hours using
  wall-clock UTC, and do not get updated during reads. bcrypt 5.0.0 runs at
  cost 12 in FastAPI's synchronous worker thread, including a dummy check
  for unknown emails. Passwords beyond the wire contract limits are rejected
  before bcrypt. The contract omits login throttling, invitation email and
  email ownership verification. [FastAPI dependency tutorial](https://github.com/fastapi/fastapi/blob/0.165.0/docs/en/docs/tutorial/dependencies/index.md), [Python 3.14.10 secrets](https://github.com/python/cpython/blob/v3.14.10/Doc/library/secrets.rst), [bcrypt 5.0.0 release](https://github.com/pyca/bcrypt/tree/5.0.0).
- The wire adapter uses the standard JSON decoder's pairs hook to reject
  duplicate keys. It enforces media type, UTF-8, Unicode scalars, strict
  field types and the contract's error precedence. An encoded slash stays
  in its raw path segment through routing so ID validation can report it
  after authentication. Compact RFC 9457 problems use fixed public details
  for unauthenticated, hidden and internal errors. [Python 3.14.10 JSON decoder](https://github.com/python/cpython/blob/v3.14.10/Doc/library/json.rst), [Uvicorn 0.55.0 httptools ASGI path and raw path](https://github.com/Kludex/uvicorn/blob/0.55.0/uvicorn/protocols/http/httptools_impl.py), [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html).

## Work hierarchy and lifecycle

- SQLModel maps the canonical hierarchy with composite organisation and
  parent keys and marks only the parent ID as writable in relationship joins.
  SQLAlchemy eager loads the shallow references for each page and the ten-task
  work order preview. The request's read-only repeatable-read snapshot also
  covers visibility, totals and roll-ups. SQLAlchemy's `union()` selects owned
  and assigned work order IDs through the canonical indexes before filtering
  and paging. Restricted reads avoid repeating assignment lookups for each
  candidate order (#186). Search uses the
  canonical ASCII-folded trigram expression with bound, escaped values.
  PostgreSQL bigint arithmetic and filtered aggregates calculate exact task
  and project totals. [SQLAlchemy 2.1.9 relationship joins](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/doc/build/orm/join_conditions.rst),
  [relationship loading](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/doc/build/orm/queryguide/relationships.rst),
  [SQL expression operators](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/lib/sqlalchemy/sql/operators.py),
  [PostgreSQL 18 aggregate expressions](https://www.postgresql.org/docs/18/sql-expressions.html#SYNTAX-AGGREGATES),
  [transaction isolation](https://www.postgresql.org/docs/18/transaction-iso.html),
  [canonical query mappings](../../../../schema/README.md#query-mappings).
- Work commands take `FOR SHARE` on the organisation and re-read grants. Notification
  mark-read updates only rows for the recipient. Work commands lock the
  work order for version, lifecycle and task position changes, and lock the
  project before committed value checks and related writes. They lock affected
  memberships in numeric ID order before assignment and schedule checks.
  Bulk task selections and membership locks bind ID collections as bigint
  arrays to keep the number of parameters fixed. Work order creation increments its counter with `UPDATE … RETURNING` in
  the transaction that inserts the record. Business versions, cascades and
  activity records commit together. Draft task deletion explicitly removes
  comments and attachment metadata under canonical restrictive foreign keys.
  Object deletion and notification dispatch follow the successful commit.
  [SQLAlchemy 2.1.9 row locking](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/lib/sqlalchemy/sql/selectable.py),
  [DML and RETURNING](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/doc/build/tutorial/data_update.rst),
  [PostgreSQL 18 explicit locking](https://www.postgresql.org/docs/18/explicit-locking.html),
  [array comparisons](https://www.postgresql.org/docs/18/functions-comparisons.html#FUNCTIONS-COMPARISONS-ANY-SOME),
  [UPDATE](https://www.postgresql.org/docs/18/sql-update.html).
- Pydantic validates the selected command after the wire and permission checks,
  using validators for canonical decimal strings, Gregorian dates and offset
  instants. Schedule comparisons retain database precision. Python's
  `ZoneInfo` converts one business-clock observation per response to the
  organisation's local date for overdue calculations. Command timestamps use
  wall-clock UTC. [Pydantic 2.14.4 validators](https://github.com/pydantic/pydantic/blob/v2.14.4/docs/concepts/validators.md),
  [PostgreSQL 18 date and time types](https://www.postgresql.org/docs/18/datatype-datetime.html),
  [Python 3.14.10 zoneinfo](https://github.com/python/cpython/blob/v3.14.10/Doc/library/zoneinfo.rst).

## Collaboration and storage

- Comments and attachments resolve typed parents through the work visibility
  queries. Mutations take a shared organisation lock for grants and lock the
  parent work order or project through lifecycle checks and activity writes. Activity paging uses an SQLModel record-type
  predicate for full work visibility and applies current visibility in
  PostgreSQL before ordering and paging, with saved work order ancestry for
  deleted task contributions. The dashboard uses SQL aggregates in the
  same read-only snapshot as authentication and organisation access.
- The multipart dependency uses Starlette 1.10.0's `MultiPartParser` and
  `UploadFile` backed by python-multipart 0.0.34. The standard parser keeps
  duplicate parts and extra names in its multidict. The entry rejects both
  with 422 and returns 400 if the parser's part count or text size limits
  are exceeded. The standard upload API exposes the decoded filename and
  full Content-Type header, including parameters. The parser may strip
  legacy Windows paths. The entry validates the delivered filename and
  permits an optional UTF-8 charset for plain text and CSV. Text part
  Content-Type and charset parameters do not affect validation. The entry
  validates the delivered parent type and ID against the ASCII enum and
  decimal ID rules. Starlette can fall back to Latin-1 for undecodable text.
  A delivered identifier outside those rules gets a `multipart` field error.
  The application authorises uploads and returns the database connection
  before reading the body. The parser spools files above 1 MiB and nginx
  bounds the full request envelope.
  [Starlette request files](https://github.com/Kludex/starlette/blob/1.10.0/docs/requests.md),
  [Starlette form parser](https://github.com/Kludex/starlette/blob/1.10.0/starlette/formparsers.py),
  [python-multipart 0.0.34](https://pypi.org/project/python-multipart/0.0.34/).
- The pinned python-multipart release leaves final-state validation to callers.
  The dependency uses its public `on_end` callback through Starlette's
  `MultiPartParser.on_end` method. This relies on a Starlette internal class
  and requires re-verification on every Starlette re-pin. If the request ends before that callback,
  the parser's normal error path closes the spooled files and the dependency
  returns 400 before storage. Multipart framing, decoded values, headers and
  spooling use the standard parser.
  [python-multipart callback API](https://github.com/Kludex/python-multipart/blob/0.0.34/python_multipart/multipart.py),
  [contract parser decision](https://github.com/TLB-Labs/web-benchmark/pull/124),
  [text part compliance decision](https://github.com/TLB-Labs/web-benchmark/pull/138).
- boto3 and botocore 1.44.17 use the configured endpoint, credentials and
  path-style setting with default checksums. FastAPI's lifespan sets up one
  client for uploads and downloads and one for readiness in each web worker.
  Celery's child-init signal constructs the worker's client after fork.
  Attachments and reports are
  sent with known-length, file-backed `PutObject` calls. Downloads stream
  128 KiB chunks with an explicit length and close the response body when
  the ASGI response ends. The application rechecks visibility, permissions
  and lifecycle before committing attachment metadata. A failed commit or
  interrupted upload can leave an unused object. Timed-out, killed or
  superseded report attempts can likewise leave private objects. These
  objects have no automated cleanup. [S3 prototype decision](https://github.com/TLB-Labs/web-benchmark/issues/27),
  [botocore streaming response](https://github.com/boto/botocore/blob/1.44.17/botocore/response.py),
  [boto3 client concurrency](https://boto3.amazonaws.com/v1/documentation/api/1.44.17/guide/clients.html#multithreading-or-multiprocessing-with-clients).

## Workers and reports

- One Celery 5.7.0 process group runs with the prefork pool, baseline concurrency one
  and prefetch one in every allocation. It uses late acknowledgements,
  rejection on worker loss and on hard timeout, cancellation on broker
  connection loss, a 125-second hard limit and a 120-second soft limit.
  Kombu 5.7.0 uses 135-second Redis visibility and one-second restore scan
  and throttle settings. Retries from a failed handler are delayed by two
  seconds. Kombu starts its visibility timer at delivery. A delayed retry or
  a message waiting behind a long report can be redelivered and consume an
  attempt. The PostgreSQL guard prevents duplicate publication. The Celery
  ready signal publishes a marker via atomic rename.
  The platform sends SIGTERM and enforces the 30-second process-group
  deadline. Worker clients read the platform-provided database, broker and
  S3 URLs at runtime. [Queue prototype decision](https://github.com/TLB-Labs/web-benchmark/issues/29),
  [Celery configuration](https://github.com/celery/celery/blob/v5.7.0/docs/userguide/configuration.rst),
  [Celery worker signals](https://github.com/celery/celery/blob/v5.7.0/docs/userguide/signals.rst),
  [Kombu Redis transport](https://github.com/celery/kombu/blob/v5.7.0/kombu/transport/redis.py).
- Web commands enqueue after PostgreSQL commit. A process exit or broker
  error at that point can lose the job, leaving a report queued, a deleted
  attachment's object stored or a notification batch undelivered. The client
  can receive 503 after the command commits, or 504 if nginx times out
  during publication retries. A client retry can duplicate the command.
  Notification recipients and event snapshots are fixed in the command transaction.
  On replay PostgreSQL's unique keys and `ON CONFLICT DO NOTHING`
  prevent duplicate notifications and associated events. S3 deletion is
  idempotent. [PostgreSQL 18 INSERT](https://www.postgresql.org/docs/18/sql-insert.html).
- The PostgreSQL attempt ledger is a gap filler for Celery's Redis
  redeliveries, which do not count killed starts. SQLAlchemy locks the job
  row and persists each start before work. An exhausted delivery records
  one terminal failure, including after a third hard kill. Report
  publication also checks `reports.attempt_number` and the current
  terminal state. Job transactions use the remaining monotonic
  120-second budget as PostgreSQL's transaction timeout. Celery's soft
  time limit also bounds time spent outside PostgreSQL. Queue inspection
  reads Redis list lengths and its unacknowledged delivery index, and
  counts failed PostgreSQL ledger rows. It is an observation across
  two stores, so it can see an in-progress handoff. Ledger rows are
  retained with no automatic pruning. [PostgreSQL 18 transaction timeout](https://www.postgresql.org/docs/18/runtime-config-client.html#GUC-TRANSACTION-TIMEOUT),
  [Kombu acknowledgement emulation](https://github.com/celery/kombu/blob/v5.7.0/kombu/transport/redis.py).
- Report requests lock the requester's membership for idempotency. The worker
  reads eligibility, currency and the work hierarchy in one read-only
  repeatable-read snapshot. PostgreSQL checks the exact local closed date,
  with a wider UTC range for the canonical closed-time index. SQLAlchemy
  fetches rows in batches of 512 and Python's CSV writer spools the result
  with CRLF and formula protection. The worker uses a fresh object key per
  attempt, then publishes it and the terminal notification atomically in
  PostgreSQL. Report job transactions take `FOR SHARE` on the organisation
  before locking the report, so directory commands cannot change the
  requester's membership during publication.
  [SQLAlchemy 2.1.9 streaming ORM results](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/doc/build/orm/queryguide/api.rst),
  [Python 3.14.10 csv](https://github.com/python/cpython/blob/v3.14.10/Doc/library/csv.rst).

## Activity pagination

- SQLModel and SQLAlchemy sum the exact counts of disjoint activity visibility branches. The ordered page uses the combined predicate and eager-loads actors in the same snapshot. [Canonical index overlay](../../../../schema/index-overlays/v2.json)
