# Recommended production stacks: Django and FastAPI

Ticket: [#8](https://github.com/TLB-Labs/web-benchmark/issues/8). Checked 2026-12-02 against official docs, tagged source and PyPI. Nothing was installed or run. Versions are the latest final release on PyPI and dates are upload dates. "**Inference**" marks my judgement rather than a source's claim.

## Summary

- **Django:** Django 6.1.3 + Django REST Framework 3.18.3, Django ORM and migrations, psycopg 3.3.9, sync views under Gunicorn 27.0.1 (WSGI), redis-py cache backend, django-storages for S3. Celery 5.7.0 is the mature job runner; Django's own Tasks framework ships no worker.
- **FastAPI:** FastAPI 0.165.0 + Pydantic 2.14.4, SQLModel 0.0.50 on SQLAlchemy 2.1.9, Alembic 1.20.1, psycopg 3.3.9, plain `def` endpoints, PyJWT + pwdlib (Argon2id), `fastapi run --workers N` (Uvicorn 0.55.0). Jobs, storage, Redis and authorisation are the builder's choice.
- **Python:** 3.14.10. 3.15.2 is out and both frameworks support it, but Celery 5.7.0 officially stops at 3.14.
- **Real choices left for a human:** DRF or Django Ninja; Celery or Django Tasks; SQLModel (FastAPI's preference) or plain SQLAlchemy; sync or async database access; Gunicorn worker class; and one password-hash cost for all entries.
- **Neither project documents a multi-tenancy recipe that I found.** Row-level scoping by tenant column has to be specified by us.

## Versions

| Package | Version | Date | Source |
|---|---|---|---|
| Python | 3.14.10 / 3.15.2 | 2026-10-25 | [endoflife.date](https://endoflife.date/python) (secondary; patch numbers match the [official image list](https://github.com/docker-library/official-images/blob/master/library/python)) |
| Django | 6.1.3 | 2026-11-03 | [PyPI](https://pypi.org/project/Django/6.1.3/) |
| djangorestframework | 3.18.3 | 2026-10-06 | [PyPI](https://pypi.org/project/djangorestframework/3.18.3/) |
| drf-spectacular | 0.30.0 | 2026-07-06 | [PyPI](https://pypi.org/project/drf-spectacular/0.30.0/) |
| django-filter | 26.2 | 2026-10-03 | [PyPI](https://pypi.org/project/django-filter/26.2/) |
| django-ninja | 1.8.0 | 2026-11-08 | [PyPI](https://pypi.org/project/django-ninja/1.8.0/) |
| FastAPI | 0.165.0 | 2026-11-18 | [PyPI](https://pypi.org/project/fastapi/0.165.0/) |
| Starlette | 1.10.0 | 2026-10-24 | [PyPI](https://pypi.org/project/starlette/1.10.0/) |
| Pydantic / pydantic-settings | 2.14.4 / 2.16.3 | 2026-11-19 / 11-13 | [PyPI](https://pypi.org/project/pydantic/2.14.4/), [PyPI](https://pypi.org/project/pydantic-settings/2.16.3/) |
| SQLModel | 0.0.50 | 2026-11-13 | [PyPI](https://pypi.org/project/sqlmodel/0.0.50/) |
| SQLAlchemy | 2.1.9 | 2026-11-16 | [PyPI](https://pypi.org/project/SQLAlchemy/2.1.9/) |
| Alembic | 1.20.1 | 2026-10-22 | [PyPI](https://pypi.org/project/alembic/1.20.1/) |
| psycopg / psycopg-pool | 3.3.9 / 3.3.3 | 2026-11-12 / 09-22 | [PyPI](https://pypi.org/project/psycopg/3.3.9/), [PyPI](https://pypi.org/project/psycopg-pool/3.3.3/) |
| asyncpg | 0.32.0 | 2026-10-06 | [PyPI](https://pypi.org/project/asyncpg/0.32.0/) |
| Gunicorn | 27.0.1 | 2026-11-12 | [PyPI](https://pypi.org/project/gunicorn/27.0.1/) |
| Uvicorn / uvicorn-worker | 0.55.0 / 0.4.0 | 2026-11-28 / 2025-09-20 | [PyPI](https://pypi.org/project/uvicorn/0.55.0/), [PyPI](https://pypi.org/project/uvicorn-worker/0.4.0/) |
| Celery | 5.7.0 | 2026-11-05 | [PyPI](https://pypi.org/project/celery/5.7.0/) |
| django-tasks-db / django-tasks-rq | 0.13.0 / 0.12.0 | 2026-08-28 / 02-06 | [PyPI](https://pypi.org/project/django-tasks-db/0.13.0/), [PyPI](https://pypi.org/project/django-tasks-rq/0.12.0/) |
| redis-py / hiredis | 8.2.0 / 3.5.0 | 2026-11-23 / 10-15 | [PyPI](https://pypi.org/project/redis/8.2.0/), [PyPI](https://pypi.org/project/hiredis/3.5.0/) |
| django-storages | 1.14.6 | 2025-04-02 | [PyPI](https://pypi.org/project/django-storages/1.14.6/) |
| boto3 / aiobotocore | 1.44.17 / 3.10.0 | 2026-12-01 / 10-23 | [PyPI](https://pypi.org/project/boto3/1.44.17/), [PyPI](https://pypi.org/project/aiobotocore/3.10.0/) |
| argon2-cffi / pwdlib | 25.1.0 / 0.4.2 | 2025-06-03 / 2026-11-15 | [PyPI](https://pypi.org/project/argon2-cffi/25.1.0/), [PyPI](https://pypi.org/project/pwdlib/0.4.2/) |
| PyJWT | 2.15.1 | 2026-09-28 | [PyPI](https://pypi.org/project/PyJWT/2.15.1/) |
| structlog / django-structlog | 26.1.0 / 11.0.0 | 2026-06-06 / 10-24 | [PyPI](https://pypi.org/project/structlog/26.1.0/), [PyPI](https://pypi.org/project/django-structlog/11.0.0/) |
| uv | 0.13.12 | 2026-12-01 | [PyPI](https://pypi.org/project/uv/0.13.12/) |

Release-line notes:

- Django 6.1 has mainstream support to April 2027 and security support to December 2027. The current LTS is 5.2.19; 6.2 LTS is due April 2027 ([download page](https://www.djangoproject.com/download/)).
- FastAPI is still 0.x: minor releases may break, and its docs say to pin ([versions](https://fastapi.tiangolo.com/deployment/versions/)). It declares "Development Status :: 4 - Beta" and needs Python 3.11+ ([pyproject](https://github.com/fastapi/fastapi/blob/0.165.0/pyproject.toml)).
- SQLAlchemy 2.1 is the current series and 2.0 is in maintenance ([download](https://www.sqlalchemy.org/download.html)). SQLModel 0.0.50 accepts `>=2.0.14,<2.2.0` ([PyPI](https://pypi.org/project/sqlmodel/0.0.50/)).
- Python: Django 6.1 supports 3.12–3.15, with 3.15 added in 6.1.3, and recommends the latest ([FAQ](https://docs.djangoproject.com/en/6.1/faq/install/)). DRF supports 3.10–3.15 with Django 5.2–6.1 ([index](https://github.com/encode/django-rest-framework/blob/3.18.3/docs/index.md)). FastAPI lists 3.15. Celery 5.7 officially supports CPython 3.10–3.14 ([what's new](https://github.com/celery/celery/blob/v5.7.0/docs/history/whatsnew-5.7.rst)).
- x86_64 manylinux wheels exist for both 3.14 and 3.15 for psycopg-binary, uvloop, httptools, pydantic-core, hiredis, greenlet and SQLAlchemy ([example](https://pypi.org/project/psycopg-binary/3.3.9/#files); checked through PyPI JSON).

## Django

**Data access and migrations.** Built-in ORM and `migrate`. Django 6.1 supports PostgreSQL 15+, recommends the latest psycopg 3, and says psycopg2 support is likely to be deprecated ([databases](https://docs.djangoproject.com/en/6.1/ref/databases/)). New in 6.1 and useful against N+1 queries: `FETCH_PEERS` and `FETCH_RAISE` fetch modes, and database-level cascades ([6.1 notes](https://docs.djangoproject.com/en/6.1/releases/6.1/)). Psycopg recommends `psycopg[binary]` for most users; the pure-Python install is marked slow ([install](https://github.com/psycopg/psycopg/blob/3.3.9/docs/basic/install.rst)).

**API layer and validation.** Two credible choices, both on Django's official [ecosystem page](https://www.djangoproject.com/community/ecosystem/):
- *DRF 3.18.3*: serializers and viewsets. Its built-in OpenAPI generation is deprecated in favour of drf-spectacular ([docs](https://github.com/encode/django-rest-framework/blob/3.18.3/docs/topics/documenting-your-api.md)). `rest_framework/views.py` contains no async code ([source](https://github.com/encode/django-rest-framework/blob/3.18.3/rest_framework/views.py)). drf-spectacular 0.30.0 does not list Django 6.1 on PyPI.
- *Django Ninja 1.8.0*: typed functions with Pydantic 2 schemas and OpenAPI, "heavily inspired by FastAPI" ([motivation](https://github.com/vitalik/django-ninja/blob/v1.8.0/docs/docs/motivation.md)).

**Inference:** DRF for the idiomatic profile, because Ninja would make the two Python entries alike. Django does not rank them.

**Authentication.** Docs advise a custom user model at project start ([customizing](https://docs.djangoproject.com/en/6.1/topics/auth/customizing/)). Choices for an API:
- Session cookie. The deployment checklist suggests cached sessions ([checklist](https://docs.djangoproject.com/en/6.1/howto/deployment/checklist/)); `cached_db` is advised over `cache` unless the cache is definitely persistent enough ([sessions](https://docs.djangoproject.com/en/6.1/topics/http/sessions/)).
- DRF `TokenAuthentication`. DRF calls it "fairly simple" and points to django-rest-knox for expiry and multiple tokens ([authentication](https://www.django-rest-framework.org/api-guide/authentication/)).
- JWT through djangorestframework-simplejwt, which the same page lists. Its last release is 5.5.1 (2025-07-21), listing only Django ≤5.2 and Python ≤3.13 ([PyPI](https://pypi.org/project/djangorestframework-simplejwt/5.5.1/)).
- django-allauth 65.23.0 (2026-11-25), which lists Django 6.1 and has a `headless` extra ([PyPI](https://pypi.org/project/django-allauth/65.23.0/)).

**Password hashing.** Default PBKDF2-SHA256; "most users shouldn't need" to change it. The same page says the Password Hashing Competition panel recommends Argon2, via `django[argon2]` and the hasher first in `PASSWORD_HASHERS` ([passwords](https://docs.djangoproject.com/en/6.1/topics/auth/passwords/)). Source defaults: PBKDF2 1,500,000 iterations; Argon2id t=2, m=102400 KiB, p=8 ([hashers.py](https://github.com/django/django/blob/6.1.3/django/contrib/auth/hashers.py)).

**Authorisation.** Model permissions and groups are built in. Object permissions have a hook but no core implementation ([customizing](https://docs.djangoproject.com/en/6.1/topics/auth/customizing/)). DRF does not apply object permissions to lists or creates, so it says to filter the queryset and check in `perform_create()` ([permissions](https://www.django-rest-framework.org/api-guide/permissions/)). django-guardian 3.5.2 adds stored per-object permissions and is on the ecosystem page, but its [PyPI metadata](https://pypi.org/project/django-guardian/3.5.2/) stops at Django 6.0. **Inference:** tenant scoping belongs in `get_queryset()`, with role checks in DRF permission classes; guardian is not needed for roles.

**Multi-tenancy.** No official guidance found. django-tenants 4.1.3 (2026-12-02) supports Django 5.2–6.1 ([PyPI](https://pypi.org/project/django-tenants/4.1.3/)). It is not on the ecosystem page. **Inference:** a tenant foreign key is the comparable design across all entries.

**Background jobs.** Django 6.0+ has a Tasks API but "does not provide a worker mechanism"; the built-in backends are for development and testing only ([tasks](https://docs.djangoproject.com/en/6.1/topics/tasks/)). Choices:
- *Celery 5.7.0* on Redis: stable, with `delay_on_commit` and automatic Django pool closing in workers ([Django guide](https://docs.celeryq.dev/en/stable/django/first-steps-with-django.html)). Redis is one of three stable brokers ([brokers](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/index.html)). Unacknowledged tasks are redelivered after the visibility timeout, which can repeat long-ETA tasks ([redis](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html)).
- *Django Tasks* with django-tasks-db, django-tasks-rq or huey, the backends on the ecosystem page. The first two declare Beta status and list Django only up to 6.0.

Either way, enqueue with `transaction.on_commit()`, as the Tasks docs say. **Inference:** Celery is the safer production choice; Django Tasks is the more current idiom.

**File storage.** django-storages, on the ecosystem page: `storages.backends.s3.S3Storage` in `STORAGES`, with `endpoint_url` and `addressing_style` for S3-compatible servers. `file_overwrite` defaults to `True`, so same-named uploads overwrite each other ([S3 docs](https://django-storages.readthedocs.io/en/latest/backends/amazon-S3.html)). Its release is 20 months old and lists Django ≤5.1. The [changelog](https://github.com/jschneier/django-storages/blob/master/CHANGELOG.rst) holds unreleased 5.2 support.

**Redis.** The built-in `RedisCache` backend; redis-py is the native binding and hiredis is recommended ([cache](https://docs.djangoproject.com/en/6.1/topics/cache/)). django-redis 7.0.0 (2026-06-02) is the third-party alternative and lists Django ≤6.0 ([PyPI](https://pypi.org/project/django-redis/7.0.0/)).

**Logging.** Standard-library `LOGGING`. With `DEBUG=False` the default sends only `ERROR` and above, by email ([logging ref](https://docs.djangoproject.com/en/6.1/ref/logging/)), so production must configure it. structlog recommends JSON to unbuffered stdout ([practices](https://www.structlog.org/en/stable/logging-best-practices.html)) and points Django users to django-structlog ([frameworks](https://www.structlog.org/en/stable/frameworks.html)).

**Server and workers.** Django documents WSGI and ASGI and picks no server. It says to enable ASGI "in general … only … if you have asynchronous code". Transactions do not work in async mode ([async](https://docs.djangoproject.com/en/6.1/topics/async/)). **Inference:** with DRF and transactions, WSGI on Gunicorn. Gunicorn's own advice:
- Start at `2 × cores + 1`; typically 4–12 workers are enough. `sync` (default) has no keep-alive and needs a buffering proxy; `gthread` has keep-alive ([design](https://gunicorn.org/design/)).
- "We strongly recommend" a proxy in front, preferably Nginx ([deploy](https://gunicorn.org/deploy/)).

**Connection pooling.** Default `CONN_MAX_AGE` is 0: one connection per request. Choices: a positive `CONN_MAX_AGE` (the checklist suggests it), or `OPTIONS["pool"]` using psycopg-pool, per process and per alias, which requires `CONN_MAX_AGE=0`. Under ASGI, persistent connections should be disabled and the pool used ([databases](https://docs.djangoproject.com/en/6.1/ref/databases/)). psycopg-pool defaults to 4 fixed connections ([pool](https://github.com/psycopg/psycopg/blob/3.3.9/docs/api/pool.rst)). An external PgBouncer in transaction mode needs server-side cursors disabled.

## FastAPI

FastAPI ships an official "best practices" [agent skill](https://github.com/fastapi/fastapi/blob/0.165.0/fastapi/.agents/skills/fastapi/SKILL.md) in the package, and an official [full-stack template](https://github.com/fastapi/full-stack-fastapi-template). The template's latest release is 0.12.0 (2026-08-12); I read commit `f8c6c14` (2026-11-26), whose lock file holds FastAPI 0.141.1, so it trails the current release.

**Data access and migrations.** FastAPI requires no ORM; its tutorial uses SQLModel with Alembic for migrations ([SQL tutorial](https://fastapi.tiangolo.com/tutorial/sql-databases/)). The skill says to prefer SQLModel over SQLAlchemy ([other tools](https://github.com/fastapi/fastapi/blob/0.165.0/fastapi/.agents/skills/fastapi/references/other-tools.md)). The template uses SQLModel, Alembic and psycopg 3 with a sync engine ([db.py](https://github.com/fastapi/full-stack-fastapi-template/blob/f8c6c147b12bb1c4d3253cc1b06f8b5ef81b10dd/backend/app/core/db.py)). Credible alternative: SQLAlchemy 2.1 directly. SQLModel is Beta on PyPI, and its async and migration guides are still listed as "at some point" ([advanced guide](https://github.com/fastapi/sqlmodel/blob/0.0.50/docs/advanced/index.md)).

**Sync or async.** The skill: "in case of doubt, or by default, use regular `def` functions"; use `async` only when sure nothing blocks. `def` endpoints run in a thread pool of 40 tokens per process ([Starlette](https://www.starlette.dev/threadpool/)). The async alternative is `AsyncSession` with psycopg or asyncpg: it needs `sqlalchemy[asyncio]` (greenlet is no longer automatic in 2.1), `expire_on_commit=False` and no implicit lazy loading ([asyncio](https://docs.sqlalchemy.org/en/21/orm/extensions/asyncio.html)).

**Validation and serialisation.** Pydantic models with declared return types. `ORJSONResponse` and `UJSONResponse` are deprecated, per the skill.

**Authentication and hashing.** The tutorial uses OAuth2 password flow with a bearer JWT, PyJWT (HS256) and `pwdlib[argon2]` ([OAuth2 JWT](https://fastapi.tiangolo.com/tutorial/security/oauth2-jwt/)). `PasswordHash.recommended()` is Argon2 with argon2-cffi defaults ([pwdlib](https://github.com/frankie567/pwdlib/blob/v0.4.2/pwdlib/_hash.py)): t=3, m=65536 KiB, p=4 ([profiles](https://github.com/hynek/argon2-cffi/blob/25.1.0/src/argon2/profiles.py)). The template uses the same pair and also accepts bcrypt. fastapi-users 15.0.5 (2026-03-27) is a third-party option ([PyPI](https://pypi.org/project/fastapi-users/15.0.5/)). passlib, dormant since 2020, has a new release, 1.9.5 (2026-11-23) ([PyPI](https://pypi.org/project/passlib/1.9.5/)); FastAPI points to it only for legacy hashes.

**Authorisation and tenancy.** Dependencies shared at router level, per the skill. OAuth2 scopes are supported but "in many cases … overkill", and enforcement is your own code ([scopes](https://fastapi.tiangolo.com/advanced/security/oauth2-scopes/)). No tenancy recipe found.

**Background jobs.** `BackgroundTasks` for small in-process work; "bigger tools like Celery" for heavy work ([docs](https://fastapi.tiangolo.com/tutorial/background-tasks/)). Only Celery is named. Alternatives: taskiq 0.13.0 (2026-09-26), async with FastAPI integration ([README](https://github.com/taskiq-python/taskiq/tree/0.13.0)), and dramatiq 2.2.1 (2026-09-02) ([PyPI](https://pypi.org/project/dramatiq/2.2.1/)). Rule out arq: maintenance-only ([issue 510](https://github.com/python-arq/arq/issues/510)).

**File storage.** No S3 recommendation found. Uploads use `UploadFile`, spooled to disk ([files](https://fastapi.tiangolo.com/tutorial/request-files/)); `max_body_size` (0.164.0) limits bodies, which are otherwise unlimited ([limits](https://fastapi.tiangolo.com/advanced/request-body-limits/)). boto3 clients are generally thread-safe ([clients](https://docs.aws.amazon.com/boto3/latest/guide/clients.html)) and fit `def` endpoints; aiobotocore fits async.

**Redis.** No FastAPI-specific choice found. redis-py, with hiredis for faster parsing ([README](https://github.com/redis/redis-py/blob/v8.2.0/README.md)); it has sync and async clients. 8.2.0 supports Redis 7.2 and later and defaults to RESP3.

**Logging.** No structured-logging recommendation found. FastAPI now has native OpenTelemetry traces, metrics and logs, exported only when configured ([docs](https://fastapi.tiangolo.com/advanced/opentelemetry/)). structlog is as credible here as for Django.

**Server and workers.** `fastapi run --workers N`, or `uvicorn --workers`; in a cluster, one process per container; multiple workers suit a single server with Compose ([Docker](https://fastapi.tiangolo.com/deployment/docker/)). The old Gunicorn+Uvicorn base image is deprecated and there is "no reason" to use one. The docs show 4 workers as an example and give no sizing formula. `fastapi[standard]` pulls in `uvicorn[standard]`, with uvloop and httptools. Uvicorn 0.55.0 also fixes a ~40 ms keep-alive delay with `--workers` on the asyncio loop; uvloop was unaffected ([notes](https://github.com/Kludex/uvicorn/releases/tag/0.55.0)).

**Connection pooling.** SQLAlchemy `QueuePool` by default: 5 connections, overflow 10, 30 s timeout, per engine and so per process ([engines](https://docs.sqlalchemy.org/en/21/core/engines.html)). Do not share an engine's connections across forks ([pooling](https://docs.sqlalchemy.org/en/21/core/pooling.html)). The template sets `pool_pre_ping=True`. FastAPI 0.163.0 added `Depends(max_concurrency=…)` to cap session use per process ([advanced dependencies](https://fastapi.tiangolo.com/advanced/advanced-dependencies/)). **Inference:** 40 threads against 15 connections will queue under load, so size these together.

## Container image (both)

FastAPI's docs build from `python:3.14` and advise against a pre-made base ([Docker](https://fastapi.tiangolo.com/deployment/docker/)). The template uses the same base with uv and bytecode compilation ([Dockerfile](https://github.com/fastapi/full-stack-fastapi-template/blob/f8c6c147b12bb1c4d3253cc1b06f8b5ef81b10dd/backend/Dockerfile)). I found no Dockerfile in the Django deployment pages I read. The official image's docs recommend the default tag unless space matters ([python variants](https://github.com/docker-library/docs/blob/master/python/variant-slim.md)); tags are `3.14.10-trixie` and `3.14.10-slim-trixie`. uv documents a multi-stage `-slim` build with `--no-editable` and `UV_COMPILE_BYTECODE=1` ([uv Docker](https://docs.astral.sh/uv/guides/integration/docker/)). **Inference:** multi-stage `python:3.14.10-slim-trixie` with uv, the same for both, since image size is a metric. `psycopg[binary]` bundles libpq, so slim needs no extra packages for it.

## Conflicts between sources

- **Gunicorn + Uvicorn.** Uvicorn's deployment page still opens with `gunicorn -k uvicorn.workers.UvicornWorker` for production, then says that module is deprecated in favour of uvicorn-worker ([Uvicorn](https://uvicorn.dev/deployment/)). Django documents uvicorn-worker ([Django](https://docs.djangoproject.com/en/6.1/howto/deployment/asgi/uvicorn/)). FastAPI says Gunicorn is unnecessary. Gunicorn has its own `asgi` worker needing no Uvicorn ([ASGI](https://gunicorn.org/asgi/)), yet its design page still shows the Uvicorn one.
- **Password cost differs by default:** Django PBKDF2 1.5M, Django Argon2 t=2/m=100 MiB/p=8, pwdlib t=3/m=64 MiB/p=4. Login endpoints are not comparable unless one cost is mandated.
- **Workers:** Gunicorn says `2n+1` in one place and `2–4 × cores` in another ([settings](https://gunicorn.org/reference/settings/)).

## Not verified

- No stack was installed, resolved or run. Packages whose metadata omits Django 6.1 (drf-spectacular, django-guardian, django-redis, django-tasks-db, django-tasks-rq, simplejwt, django-storages) may work; that is untested.
- PostgreSQL 19 was released on 2026-11-19 ([postgresql.org](https://www.postgresql.org/)). Psycopg 3.3.9's docs list 10–18 ([install](https://github.com/psycopg/psycopg/blob/3.3.9/docs/basic/install.rst)); Django 6.1 says "15 and higher". Compatibility with 19 is unconfirmed, so 18 is the documented choice.
- I did not check that Celery 5.7 fails on Python 3.15, only that it is not officially supported. Kombu 5.7.0 allows redis-py `>=6.4.0,<9.0.0`, which includes 8.2.0 ([PyPI](https://pypi.org/project/kombu/5.7.0/)).
- "Not found" means not in the pages read, not proof of absence.
