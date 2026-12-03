# FastAPI 0.165.0 on Uvicorn 0.55.0

This entry implements registration, sessions, the signed-in user's directory,
organisation settings, membership and role administration, and operations
for customers, projects, work orders and tasks. The shared compliance scope
covers 33 operations. Independent review and tuning are pending. Later tickets
cover comments, attachments, the activity log, dashboard and Celery/Redis
workers with a PostgreSQL attempt guard. [Issue #67](https://github.com/TLB-Labs/web-benchmark/issues/67), [issue #68](https://github.com/TLB-Labs/web-benchmark/issues/68), [fixed stacks and runtime contract](https://github.com/TLB-Labs/web-benchmark/issues/31#issuecomment-7372619105), [queue recovery decision](https://github.com/TLB-Labs/web-benchmark/issues/29).

## Serving and build

- FastAPI's published 0.165.0 release runs regular synchronous path operations
  and dependencies. The request-scoped SQLModel Session uses FastAPI's
  function-scoped yield dependency for cleanup before the response is sent.
  A small asynchronous dependency acquires raw body bytes over ASGI. The
  synchronous path operation checks visibility and permission before applying
  strict Pydantic models. The contract supplies OpenAPI and documentation.
  [FastAPI release](https://pypi.org/project/fastapi/0.165.0/), [FastAPI SQL databases tutorial](https://github.com/fastapi/fastapi/blob/0.165.0/docs/en/docs/tutorial/sql-databases.md), [yield dependencies](https://github.com/fastapi/fastapi/blob/0.165.0/docs/en/docs/tutorial/dependencies/dependencies-with-yield.md), [Pydantic 2.14.4 strict mode](https://github.com/pydantic/pydantic/blob/v2.14.4/docs/concepts/strict_mode.md).
- One Uvicorn supervisor runs worker processes on the platform's loopback
  upstream. This HTTP-only entry selects CPython's asyncio and Uvicorn's h11
  protocol, a 5-second keep-alive, a 25-second graceful shutdown timeout,
  and SIGTERM. These are the initial settings for the single-host runtime.
  Uvicorn relies on asyncio's TCP_NODELAY default. The shared nginx instance
  owns access logging. Synchronous stdlib operational JSON always uses
  metadata fields and includes a valid nginx request ID when available.
  Exception strings, arguments and tracebacks are excluded from this output
  because they may include connection details or request data.
  [FastAPI container deployment](https://github.com/fastapi/fastapi/blob/0.165.0/docs/en/docs/deployment/docker.md), [Uvicorn 0.55.0 release and process changes](https://github.com/Kludex/uvicorn/releases/tag/0.55.0), [Uvicorn configuration](https://github.com/Kludex/uvicorn/blob/0.55.0/uvicorn/config.py), [Python 3.14.10 asyncio connection defaults](https://github.com/python/cpython/blob/v3.14.10/Doc/library/asyncio-eventloop.rst), [logging](https://github.com/python/cpython/blob/v3.14.10/Doc/library/logging.rst).
- The production image uses the digest-pinned Linux amd64 official
  Python 3.14.10 slim-trixie base and runs as UID/GID 10001. uv 0.13.12 installs
  the hash-locked binary wheels from the verified build inputs, offline,
  with bytecode compilation. psycopg's binary distribution carries libpq.
  The normative IANA 2026f inventory is staged from the contract and
  verified by SHA-256. PYTHONTZPATH is empty so the pinned tzdata wheel
  supplies zone rules. [Python 3.14.10 release](https://www.python.org/downloads/release/python-31410/), [uv 0.13.12 Docker guide](https://github.com/astral-sh/uv/blob/0.13.12/docs/guides/integration/docker.md), [psycopg 3.3.9 installation](https://github.com/psycopg/psycopg/blob/3.3.9/docs/basic/install.rst), [IANA 2026f distribution](https://data.iana.org/time-zones/releases/tzdata2026f.tar.gz).
- Liveness checks the running listener. Readiness additionally issues a
  read-only PostgreSQL query and a signed S3 HEAD for the platform bucket.
  The boto3 client uses the platform's path-style setting, one attempt and
  one-second connect/read limits for the local service. Celery and Redis
  dependencies are locked for the agreed stack. This phase has no queue
  processes. [boto3 1.44.17 release](https://pypi.org/project/boto3/1.44.17/), [botocore 1.44.17 configuration](https://github.com/boto/botocore/blob/1.44.17/botocore/config.py), [S3 compatibility decision](https://github.com/TLB-Labs/web-benchmark/issues/27), [Celery 5.7.0 Redis transport](https://github.com/celery/celery/blob/v5.7.0/docs/getting-started/backends-and-brokers/redis.rst).

## Persistence and settings

- SQLModel 0.0.50 supplies the models and Session. SQLAlchemy 2.1.9 uses
  synchronous psycopg 3.3.9 connections with QueuePool pre-ping,
  no overflow, a 3-second pool wait and a 2-second connection timeout.
  The initial sizes are three Uvicorn worker processes for baseline and
  memory-scaling, two for core-scaling, and four connections per process.
  This is a maximum of 12, 12 and 8 live application connections respectively
  under a ceiling of 24. At future tuning, choose worker and pool settings
  whose product fits that ceiling. [SQLModel release](https://pypi.org/project/sqlmodel/0.0.50/), [FastAPI template engine](https://github.com/fastapi/full-stack-fastapi-template/blob/f8c6c147b12bb1c4d3253cc1b06f8b5ef81b10dd/backend/app/core/db.py), [SQLAlchemy 2.1.9 pool behavior](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/doc/build/core/pooling.rst).
- Mappings use a single bigint identity key, precision-six timestamps and
  composite foreign keys where a relationship must stay in its Organisation.
  Membership's Role join matches both columns and annotates only the role ID
  as the foreign column for assignment. The platform applies the canonical
  schema. The one-shot Alembic 1.20.1 stamp creates or updates its own
  declared version table with the preparation credentials. The serving role
  receives only the platform's runtime database URL. [ORM schema prototype](https://github.com/TLB-Labs/web-benchmark/issues/28), [SQLAlchemy 2.1.9 custom relationship joins](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/doc/build/orm/join_conditions.rst), [Alembic 1.20.1 stamp](https://github.com/sqlalchemy/alembic/blob/rel_1_20_1/alembic/command.py).
- Writes use PostgreSQL read committed transactions. Directory mutations
  serialize on the Organisation row and re-read the acting Membership and
  grants after locking. Membership updates also lock the target Membership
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
  for unauthenticated, hidden and internal errors. [Python 3.14.10 JSON decoder](https://github.com/python/cpython/blob/v3.14.10/Doc/library/json.rst), [Uvicorn 0.55.0 h11 ASGI path and raw path](https://github.com/Kludex/uvicorn/blob/0.55.0/uvicorn/protocols/http/h11_impl.py), [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html).

## Work hierarchy and lifecycle

- SQLModel maps the canonical hierarchy with composite organisation and
  parent keys and marks only the parent ID as writable in relationship joins.
  SQLAlchemy eager loads the shallow references for each page and the ten-task
  work order preview. The request's read-only repeatable-read snapshot also
  covers visibility, totals and roll-ups. Correlated `EXISTS` predicates keep
  visibility in PostgreSQL before filtering and paging. Search uses the
  canonical ASCII-folded trigram expression with bound, escaped values.
  PostgreSQL bigint arithmetic and filtered aggregates calculate exact task
  and project totals. [SQLAlchemy 2.1.9 relationship joins](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/doc/build/orm/join_conditions.rst),
  [relationship loading](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/doc/build/orm/queryguide/relationships.rst),
  [SQL expression operators](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_9/lib/sqlalchemy/sql/operators.py),
  [PostgreSQL 18 aggregate expressions](https://www.postgresql.org/docs/18/sql-expressions.html#SYNTAX-AGGREGATES),
  [transaction isolation](https://www.postgresql.org/docs/18/transaction-iso.html),
  [canonical query mappings](../../../../schema/README.md#query-mappings).
- Work commands lock the organisation and re-read grants, then lock the
  project before committed value checks and related writes. They lock affected
  memberships in numeric ID order before assignment and schedule checks.
  Bulk task selections and membership locks bind ID collections as bigint
  arrays to keep the number of parameters fixed. Work order creation increments its counter with `UPDATE … RETURNING` in
  the transaction that inserts the record. Business versions, cascades and
  activity records commit together. Draft task deletion explicitly removes
  comments and attachment metadata under canonical restrictive foreign keys.
  Commit points are marked for notification delivery and object deletion.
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
