# Recommended production stacks: Laravel and Symfony on PHP

Research for ticket #5. Sources read 2026-12-02. "Docs" links pin the commit or tag that was read. Statements marked **Inference** are ours, not the project's. Nothing was installed or run.

## Summary

- **Versions**: PHP 8.5.13, Laravel 13.45.0, Octane 2.26.0, Symfony 8.2.0, FrankenPHP 1.14.0. All are stable releases.
- **Use PHP 8.5, not 8.6.** PHP 8.6.0 is 13 days old. Laravel 13 lists PHP 8.3-8.5 only, and FrankenPHP says `redis` and `apcu` have no release supporting 8.6. Untagged FrankenPHP images now ship 8.6, so pin the `php8.5` tag.
- **Most choices are settled by the frameworks**: Eloquent or Doctrine ORM, first-party migrations, validation, authorisation and queues, phpredis, Flysystem, Monolog, bcrypt.
- **Open choices**: Symfony token authentication, Symfony with or without API Platform, queue backend, web server in front of FPM, how Octane is fronted, PgBouncer, and all FPM and worker sizes.
- **Neither framework gives an FPM sizing formula.** The shipped `pm.max_children = 5` is declared a placeholder. Sizing must be measured.
- **Octane's documentation and code disagree** on default FrankenPHP workers: the docs say one per core, the code yields two per core.
- **JIT is off by default and neither framework recommends it. Preloading** is recommended by Symfony and FrankenPHP, and absent from Laravel's docs.
- **Default password costs differ** (bcrypt 12 in Laravel, 13 in Symfony), so the specification must fix one.

## 1. Versions

| Component | Version | Date | Source |
|---|---|---|---|
| PHP | 8.5.13 | 2026-11-19 | [php.net feed](https://www.php.net/releases/index.php?json&version=8&max=8) |
| PHP (newest) | 8.6.0 | 2026-11-19 | [php.net feed](https://www.php.net/releases/index.php?json&version=8&max=8) |
| Laravel framework | 13.45.0 | 2026-12-01 | [release](https://github.com/laravel/framework/releases/tag/v13.45.0) |
| Octane | 2.26.0 | 2026-11-24 | [release](https://github.com/laravel/octane/releases/tag/v2.26.0) |
| Horizon / Sanctum | 5.52.0 / 4.5.0 | 2026-11-17 | [Horizon](https://github.com/laravel/horizon/releases/tag/v5.52.0), [Sanctum](https://github.com/laravel/sanctum/releases/tag/v4.5.0) |
| Symfony | 8.2.0 (LTS: 7.4.25) | 2026-11-28 / 11-27 | [release](https://github.com/symfony/symfony/releases/tag/v8.2.0), [feed](https://symfony.com/releases.json) |
| FrankenPHP | 1.14.0 | 2026-11-21 | [release](https://github.com/php/frankenphp/releases/tag/v1.14.0) |
| Doctrine ORM / DBAL | 3.8.0 / 4.6.0 | 2026-11-14 | [ORM](https://packagist.org/packages/doctrine/orm), [DBAL](https://packagist.org/packages/doctrine/dbal) |
| Doctrine Bundle / Migrations Bundle | 3.4.2 / 4.0.1 | 2026-11-15 / 08-26 | [bundle](https://packagist.org/packages/doctrine/doctrine-bundle), [migrations](https://packagist.org/packages/doctrine/doctrine-migrations-bundle) |
| Flysystem / S3 adapter / bundle | 3.36.0 / 3.35.3 / 3.7.1 | 2026-09-02 / 08-08 / 08-10 | [core](https://packagist.org/packages/league/flysystem), [S3](https://packagist.org/packages/league/flysystem-aws-s3-v3), [bundle](https://packagist.org/packages/league/flysystem-bundle) |
| Monolog / MonologBundle | 3.13.0 / 4.1.0 | 2026-11-16 / 09-10 | [Monolog](https://packagist.org/packages/monolog/monolog), [bundle](https://packagist.org/packages/symfony/monolog-bundle) |
| phpredis | 6.3.0 (6.4.0RC2 is pre-release) | 2025-11-06 | [releases](https://github.com/phpredis/phpredis/releases) |
| nginx | 1.30.8 (1.31.10 also released) | 2026-11-23 | [releases](https://github.com/nginx/nginx/releases) |

**Why 8.5.**
- Laravel's table lists 8.3-8.5 for version 13, although its Composer constraint (`^8.3`) allows 8.6 and its CI runs one 8.6 job ([table](https://github.com/laravel/docs/blob/dbb3ba7baa7fb6f646e0d183682182ffa92858af/releases.md#support-policy), [constraint](https://github.com/laravel/framework/blob/v13.45.0/composer.json), [CI](https://github.com/laravel/framework/blob/v13.45.0/.github/workflows/tests.yml)).
- FrankenPHP 1.14.0 made 8.6 the default, and builds `redis` and `apcu` from development branches or pull requests there because no 8.6-supporting release exists ([notes](https://github.com/php/frankenphp/releases/tag/v1.14.0)).
- Symfony Docker builds from `dunglas/frankenphp:1-php8.5` ([Dockerfile](https://github.com/dunglas/symfony-docker/blob/138993880ccc17bc49d8ea74a0d3449c00465128/Dockerfile)).
- PHP 8.5 has active support until 2027-12-31 ([php.net](https://www.php.net/supported-versions.php)).

**Symfony branch.** 8.2 requires PHP 8.4.1+ and ends in July 2027; 7.4 LTS has fixes to November 2028 and security to November 2029 ([8.2](https://symfony.com/releases/8.2.json), [7.4](https://symfony.com/releases/7.4.json), [composer.json](https://github.com/symfony/symfony/blob/v8.2.0/composer.json)). Both are credible. The question asked for current releases, so 8.2.

## 2. Application layer

| Concern | Laravel 13 | Symfony 8.2 |
|---|---|---|
| Data access | Eloquent, with the query builder for set work ([docs](https://laravel.com/docs/13.x/database)) | Doctrine ORM, attribute mapping ([best practices](https://symfony.com/doc/8.2/best_practices.html)) |
| Migrations | `artisan migrate` ([docs](https://laravel.com/docs/13.x/migrations)) | DoctrineMigrationsBundle ([docs](https://symfony.com/doc/8.2/doctrine.html)) |
| Validation | Form Requests ([docs](https://laravel.com/docs/13.x/validation#form-request-validation)) | Validator constraints on DTOs with `#[MapRequestPayload]` ([docs](https://symfony.com/doc/8.2/controller.html)) |
| API auth | Sanctum ([docs](https://laravel.com/docs/13.x/sanctum)) | `access_token` authenticator, stateless firewall ([docs](https://symfony.com/doc/8.2/security/access_token.html)) |
| Authorisation | Policies, preferred over gates for "robust" apps ([docs](https://laravel.com/docs/13.x/authorization)) | Voters for fine-grained rules ([best practices](https://symfony.com/doc/8.2/best_practices.html)) |
| Jobs | Queues, with Horizon on Redis ([docs](https://laravel.com/docs/13.x/queues)) | Messenger ([docs](https://symfony.com/doc/8.2/messenger.html)) |
| Files | Filesystem (`s3` disk) ([docs](https://laravel.com/docs/13.x/filesystem)) | No Symfony component; league/flysystem-bundle ([README](https://github.com/thephpleague/flysystem-bundle/blob/3.7.1/README.md)) |
| Redis | phpredis ([docs](https://laravel.com/docs/13.x/redis)) | phpredis, Relay or Predis ([docs](https://symfony.com/doc/8.2/components/cache/adapters/redis_adapter.html)) |
| Logging | Monolog channels ([docs](https://laravel.com/docs/13.x/logging)) | MonologBundle ([docs](https://symfony.com/doc/8.2/logging.html)) |

### Multi-tenancy
Neither framework ships tenancy. For a shared schema, the first-party tools are Eloquent global scopes ("make sure every query for a given model receives certain constraints", [docs](https://laravel.com/docs/13.x/eloquent#global-scopes)) and Doctrine SQL filters ([docs](https://www.doctrine-project.org/projects/doctrine-orm/en/3.8/reference/filters.html)). Third-party alternatives exist for Laravel: [stancl/tenancy](https://packagist.org/packages/stancl/tenancy) 3.10.1 and [spatie/laravel-multitenancy](https://packagist.org/packages/spatie/laravel-multitenancy) 4.3.2. Their tenancy models were not evaluated.

Two warnings:
- Neither tool rewrites raw SQL. Inference from the docs: both hook into ORM query building.
- **Inference, worker mode.** In Symfony, DoctrineBundle resets an open entity manager by calling `clear()` ([Registry](https://github.com/doctrine/DoctrineBundle/blob/3.4.2/src/Registry.php)), which clears the unit of work; the filter collection is a separate property ([EntityManager](https://github.com/doctrine/orm/blob/3.8.0/src/EntityManager.php)). Tenant filter parameters may therefore survive into the next request and must be set on every request.

### Authentication and password hashing
- **Laravel.** Sanctum stores tokens in a table and writes `last_used_at` on every token-authenticated request by default; `sanctum.last_used_at = false` disables it ([Guard](https://github.com/laravel/sanctum/blob/v4.5.0/src/Guard.php), [provider](https://github.com/laravel/sanctum/blob/v4.5.0/src/SanctumServiceProvider.php)). That is a database write per API request. Passport is the OAuth2 alternative ([docs](https://laravel.com/docs/13.x/passport)).
- **Symfony.** You supply a token handler. Choices: an opaque token looked up in a repository, the docs' own example; built-in OIDC/JWT handling ([docs](https://symfony.com/doc/8.2/security/access_token.html)); or [LexikJWT](https://packagist.org/packages/lexik/jwt-authentication-bundle) 3.2.0 (2025-12-20). The opaque handler is the closest match to Sanctum.
- **Hashing.** Laravel defaults to bcrypt, 12 rounds ([config](https://github.com/laravel/framework/blob/v13.45.0/config/hashing.php)). Symfony recommends `auto`, currently bcrypt ([best practices](https://symfony.com/doc/8.2/best_practices.html)), cost 13 ([source](https://github.com/symfony/symfony/blob/v8.2.0/src/Symfony/Component/PasswordHasher/Hasher/NativePasswordHasher.php)). Inference: one cost step doubles the work, so logins would be incomparable. Argon2id is available in both.

### Jobs
- **Laravel.** Docs describe Redis and database queues and point Redis users to Horizon. The skeleton's default is `database` ([.env.example](https://github.com/laravel/laravel/blob/f32d7019cbd0ab0c378b3154c551d0c60c553ebc/.env.example)), which uses `FOR UPDATE SKIP LOCKED` on PostgreSQL ([source](https://github.com/laravel/framework/blob/v13.45.0/src/Illuminate/Queue/DatabaseQueue.php)). Horizon requires Redis. Docs example: Supervisor, `queue:work --sleep=3 --tries=3 --max-time=3600`, `numprocs=8` ([docs](https://laravel.com/docs/13.x/queues#supervisor-configuration)). Horizon's production default is at most 10 processes, auto-balanced, 128 MB each ([config](https://github.com/laravel/horizon/blob/v5.52.0/config/horizon.php)). These are examples, not sizing advice.
- **Symfony.** Messenger's Flex default DSN is `doctrine://default?auto_setup=0`, with Redis and AMQP as alternatives ([recipe](https://github.com/symfony/recipes/tree/02f4bd3903e5f1a40a73fbf81e4325ef8187c21c/symfony/messenger/8.2)); it too uses `SKIP LOCKED` ([source](https://github.com/symfony/symfony/blob/v8.2.0/src/Symfony/Component/Messenger/Bridge/Doctrine/Transport/Connection.php)). The Redis transport uses streams, needs phpredis, and needs a unique consumer name per worker. Docs say to run under Supervisor or systemd with limits such as `--time-limit=3600 --memory-limit=128M` ([docs](https://symfony.com/doc/8.2/messenger.html#deploying-to-production)).
- Both credible: Redis or PostgreSQL. Using Redis in both keeps queue load off the measured database.

### Object storage
- Laravel: `composer require league/flysystem-aws-s3-v3 "^3.0"`; for compatible stores, change `endpoint`. The docs' examples are RustFS, DigitalOcean Spaces, Vultr, R2 and Hetzner; MinIO is not listed ([docs](https://laravel.com/docs/13.x/filesystem#amazon-s3-compatible-filesystems)). Path style is the `AWS_USE_PATH_STYLE_ENDPOINT` variable in `.env.example`.
- Symfony: flysystem-bundle over the same adapter. [async-aws/s3](https://packagist.org/packages/async-aws/s3) 3.5.0 is a lighter SDK. Using the AWS adapter in both keeps clients equal.

### Redis and logging
- Laravel "encourages" phpredis; skeleton default `REDIS_CLIENT=phpredis`, `REDIS_PERSISTENT=false` ([config](https://github.com/laravel/laravel/blob/f32d7019cbd0ab0c378b3154c551d0c60c553ebc/config/database.php)).
- Symfony picks phpredis, then Relay, then Predis; persistence defaults off ([docs](https://symfony.com/doc/8.2/components/cache/adapters/redis_adapter.html)). The recipe's app cache is the filesystem unless configured ([recipe](https://github.com/symfony/recipes/blob/02f4bd3903e5f1a40a73fbf81e4325ef8187c21c/symfony/framework-bundle/8.2/config/packages/cache.yaml)).
- Logging: Laravel's skeleton writes `storage/logs/laravel.log` at `debug`. A `stderr` channel exists, and its formatter is set by `LOG_STDERR_FORMATTER` ([config](https://github.com/laravel/laravel/blob/f32d7019cbd0ab0c378b3154c551d0c60c553ebc/config/logging.php)). Symfony's production recipe is JSON to stderr through `fingers_crossed`, which writes debug detail only when an error occurs ([recipe](https://github.com/symfony/recipes/blob/02f4bd3903e5f1a40a73fbf81e4325ef8187c21c/symfony/monolog-bundle/3.7/config/packages/monolog.yaml)). Default volumes differ, so the spec must set one level and format.

## 3. PHP-FPM entries

**Web server.** Laravel documents nginx with FPM over a Unix socket ([docs](https://laravel.com/docs/13.x/deployment#nginx)). Symfony documents FrankenPHP/Caddy, nginx and Apache ([docs](https://symfony.com/doc/8.2/setup/web_server_configuration.html)). nginx is the only one documented by both. Neither documents FastCGI keepalive.

**Pool sizing.**
- The shipped file is `pm = dynamic`, `max_children = 5`, start 2, spare 1-3; it says the values assume "a server without much resources. Don't forget to tweak pm.*" ([www.conf](https://github.com/php/php-src/blob/php-8.5.13/sapi/fpm/www.conf.in)).
- `pm = static` is a fixed number of children; `pm.max_requests` defaults to 0 (endless). The status page reports listen queue length and idle workers (same file).
- The PHP manual defines `max_children` as the concurrent-request limit, and gives no formula ([manual](https://www.php.net/manual/en/install.fpm.configuration.php)).
- **Inference**: use `static`, with memory as the upper bound (children x peak RSS) and PostgreSQL connections as another. Choose the count by a sweep at each core cap (for example 1x, 2x, 4x cores), watching the listen queue, then freeze it.

## 4. FrankenPHP entries

### Defaults and worker counts
- Worker default is 2 x GOMAXPROCS threads; FrankenPHP "strongly recommend[s] changing these values" after load testing, with `max_threads x memory_limit < available memory` ([docs](https://frankenphp.dev/docs/performance/), [source](https://github.com/php/frankenphp/blob/v1.14.0/frankenphp.go)).
- In 1.14, worker threads come on top of `num_threads`, with at least one thread left for non-worker requests ([docs](https://frankenphp.dev/docs/worker/)). Older tuning guides may not apply.
- The default reads the CPU budget: FrankenPHP is built with Go 1.27 ([go.mod](https://github.com/php/frankenphp/blob/v1.14.0/go.mod)), and Go since 1.25 follows cgroup CPU limits ([Go notes](https://go.dev/doc/go1.25)). So an explicit count is needed for a run at fixed size.
- **Discrepancy.** Laravel's docs: "an application request worker for each CPU core". The FrankenPHP command turns `auto` into 0, which omits `num` from the Caddyfile, which makes FrankenPHP start 2 x CPUs ([docs](https://laravel.com/docs/13.x/octane#specifying-the-worker-count), [command](https://github.com/laravel/octane/blob/v2.26.0/src/Commands/StartFrankenPhpCommand.php), [Caddyfile](https://github.com/laravel/octane/blob/v2.26.0/src/Commands/stubs/Caddyfile)). Read from source, not run. Always pass `--workers`.

### Laravel Octane
- Needs FrankenPHP 1.13.2+ ([source](https://github.com/laravel/octane/blob/v2.26.0/src/Commands/Concerns/InstallsFrankenPhpDependencies.php)). Workers restart after 500 requests; maximum execution time is 30 s ([docs](https://laravel.com/docs/13.x/octane)).
- **Two credible topologies.** Laravel says production Octane "should" sit behind nginx or Apache; FrankenPHP's docs run it directly ([Octane](https://laravel.com/docs/13.x/octane#serving-your-application-via-nginx), [FrankenPHP](https://frankenphp.dev/docs/laravel/)). Inference: with no static files and TLS decided elsewhere, nginx adds a hop and little else.
- `config/octane.php` defaults to `roadrunner`, so set `frankenphp` ([config](https://github.com/laravel/octane/blob/v2.26.0/config/octane.php)).
- Docs' container is `FROM dunglas/frankenphp` with `pcntl`, entry point `octane:frankenphp` (its tag now means PHP 8.6).

### Symfony worker mode
- Native since Symfony 7.4; `runtime/frankenphp-symfony` is only for older versions ([docs](https://frankenphp.dev/docs/symfony/)).
- Restarts after 500 requests by default (`FRANKENPHP_LOOP_MAX`) ([source](https://github.com/symfony/symfony/blob/v8.2.0/src/Symfony/Component/Runtime/SymfonyRuntime.php)). The kernel is reused; `FRANKENPHP_RESET_KERNEL=1` gives a fresh one at "a noticeable performance cost". Stateful services implement `ResetInterface` ([docs](https://symfony.com/doc/8.2/components/runtime.html)).
- FrankenPHP recommends Symfony Docker as the starting point ([docs](https://frankenphp.dev/docs/symfony/)).

### Failure mode
All requests share one process. On current PHP patch releases, exceeding the hard memory limit (twice `memory_limit` by default) ends the process and every in-flight request; FPM loses one child ([known issues](https://frankenphp.dev/docs/known-issues/)). A restart policy is required.

## 5. OPcache, JIT, preloading

| Setting | PHP default | Recommendation |
|---|---|---|
| OPcache | Built in and always loaded since 8.5; `opcache.enable=1` | Keep on |
| `memory_consumption` | 128 | 256 (Symfony) |
| `interned_strings_buffer` | 8 | 32 (Symfony) |
| `max_accelerated_files` | 10000 | 32531 (Symfony) |
| `validate_timestamps` | 1 | 0, restart on deploy (Symfony) |
| `realpath_cache_size` / `ttl` | 4096K / 120 | 4096K / 600 (Symfony) |
| JIT | `opcache.jit=disable` | No framework recommendation |
| Preload | unset | `config/preload.php` (Symfony) |

Sources: [8.5 UPGRADING](https://github.com/php/php-src/blob/php-8.5.13/UPGRADING), [defaults](https://github.com/php/php-src/blob/php-8.5.13/php.ini-production), [Symfony performance](https://symfony.com/doc/8.2/performance.html), [JIT source, 8.5.13](https://github.com/php/php-src/blob/php-8.5.13/ext/opcache/zend_accelerator_module.c).

- **Laravel publishes no OPcache, JIT, preload or FPM values**: searching its 13.x docs found none. Inference: apply Symfony's values to both, since they are server settings and FrankenPHP calls most of that page "useful even if you don't use Symfony" ([docs](https://frankenphp.dev/docs/performance/)).
- **JIT**: off by default since 8.4. The manual says tracing is "recommended for most users" among the modes ([manual](https://www.php.net/manual/en/opcache.configuration.php)). Symfony and FrankenPHP checklists omit it. Idiomatic production means off.
- **Preloading**: Symfony and FrankenPHP recommend it; Symfony Docker enables it. Laravel ships no preload file. Inference: in worker mode the gain is mostly start-up. Symfony with and Laravel without is the idiomatic pair.
- **Warm-up**: `composer install --no-dev` with an optimised autoloader; `artisan optimize` ([docs](https://laravel.com/docs/13.x/deployment#optimization)); `APP_ENV=prod APP_DEBUG=0 bin/console cache:clear` and `composer dump-env prod` ([docs](https://symfony.com/doc/8.2/deployment.html)). Symfony 8.2 also recommends the `deepclone` extension (0.8.13, pre-1.0, [release](https://github.com/symfony/php-ext-deepclone/releases)); optional.

## 6. Database connections

- **Inference: no in-process pool is shared between workers.** Each FPM child or worker thread holds its own connection, so maximum connections = children (or threads) + queue workers.
- **FPM**: default is a new connection per request. PDO persistent connections reuse one per child, and the manual says they are used for "Apache 2 Handler" and "FPM/FastCGI" server APIs and "for any other value ... will not persist" ([manual](https://www.php.net/manual/en/features.persistent-connections.php)). Neither framework recommends them.
- **Octane** keeps connections between requests: `DisconnectFromDatabases` is commented out by default ([config](https://github.com/laravel/octane/blob/v2.26.0/config/octane.php)).
- **Symfony worker mode** keeps connections too; DoctrineBundle closes idle ones after `idle_connection_ttl` (600 s) ([docs](https://symfony.com/doc/8.2/service_container.html), [config](https://github.com/doctrine/DoctrineBundle/blob/3.4.2/src/DependencyInjection/Configuration.php)).
- **PgBouncer** ([1.26.1](https://github.com/pgbouncer/pgbouncer/releases), 2026-10-14) is an option: Laravel's `pooled` setting turns on emulated prepares and uses a `direct` connection for migrations ([docs](https://laravel.com/docs/13.x/database#pooled-postgresql-connections)). Equivalent Symfony/Doctrine guidance was not found.
- **Inference**: FPM pays connection setup per request and worker mode does not. That is a real difference and part of what a reader compares; whether to allow a pooler or persistent connections must be decided once for all entries.

## 7. Container images

- **FPM**: `php:8.5.13-fpm-trixie` plus nginx `1.30.8`. No official Laravel or Symfony FPM image was found. The official image does not select a `php.ini`; it "strongly" recommends copying `php.ini-production` ([docs](https://github.com/docker-library/docs/blob/master/php/content.md)). [serversideup/docker-php](https://github.com/serversideup/docker-php) 5.2.2 is a community alternative.
- **FrankenPHP**: `dunglas/frankenphp:1.14.0-php8.5-trixie`, pinned by digest. Tags are rebuilt in place. Debian (glibc) is recommended over Alpine (musl) ([docker](https://frankenphp.dev/docs/docker/), [performance](https://frankenphp.dev/docs/performance/)). Read 2026-12-02: index digest `sha256:b8e0919047838ea32771ef573d74df9a9128de1e908a999366e26c11bc6e7ba4`, 211,568,713 bytes compressed on amd64; the FPM image is 177,784,075 bytes ([tags](https://hub.docker.com/r/dunglas/frankenphp/tags), [php](https://hub.docker.com/_/php/tags)). nginx and extensions are excluded.
- **Symfony Docker** has a multi-stage production target: `debian:13-slim`, non-root ([Dockerfile](https://github.com/dunglas/symfony-docker/blob/138993880ccc17bc49d8ea74a0d3449c00465128/Dockerfile)). Its Caddyfile enables Mercure and Vulcain, which an API does not need. Its entrypoint runs migrations at start, which would pollute cold-start timing ([entrypoint](https://github.com/dunglas/symfony-docker/blob/138993880ccc17bc49d8ea74a0d3449c00465128/frankenphp/docker-entrypoint.sh)).
- **Extensions**: `pdo_pgsql`, `redis`, `intl`, `zip`; `pcntl` for Octane, per its docs. No stock image has been checked for which are preinstalled.

## 8. Credible alternatives to decide

1. Symfony: plain controllers or [API Platform](https://packagist.org/packages/api-platform/symfony) 5.0.9. Controllers are in Symfony's own guidance; API Platform is separately maintained.
2. Symfony tokens: opaque (recommended, matches Sanctum) or JWT.
3. Queue: Redis (recommended) or PostgreSQL.
4. Octane: direct (recommended) or behind nginx.
5. PgBouncer or persistent PDO: none by default.
6. Symfony 8.2 (recommended) or 7.4 LTS.

## 9. Not verified

- Nothing was run: no image was built, and no worker, pool, JIT or preload value was measured.
- phpredis 6.3.0 was not shown by its own notes to support PHP 8.5; it requires PHP 7.4+ ([package.xml](https://github.com/phpredis/phpredis/blob/6.3.0/package.xml)). Build it first.
- Whether PDO persistent connections work under FrankenPHP: the manual's wording above would exclude it, and FrankenPHP's docs do not address it.
- The Octane worker-count reading and the Doctrine filter inference come from source only.
- PHP defaults were checked at tag 8.5.13; the cited PHP manual pages are unversioned.
- Doctrine, Redis and S3 behaviour under ZTS threads was not researched.
