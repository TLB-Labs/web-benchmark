# Queue recovery prototype

Disposable synthetic workers for [#29](https://github.com/TLB-Labs/web-benchmark/issues/29). The rules come from [#14, Background work and Reports](https://github.com/TLB-Labs/web-benchmark/issues/14), and the queue choices come from [#16, First-release stack choices](https://github.com/TLB-Labs/web-benchmark/issues/16). Pins come from the resolutions and their linked research branches [#2](https://github.com/TLB-Labs/web-benchmark/issues/2), [#5](https://github.com/TLB-Labs/web-benchmark/issues/5), [#6](https://github.com/TLB-Labs/web-benchmark/issues/6), [#7](https://github.com/TLB-Labs/web-benchmark/issues/7), [#8](https://github.com/TLB-Labs/web-benchmark/issues/8) and [#26](https://github.com/TLB-Labs/web-benchmark/issues/26).

## Results

| Backend | (a) Healthy for 120 s | (b) Rerun within 60 s | (c) Three tries, then failed | (d) Stop accepting work and exit within 30 s, then recover | (e) One guarded effect |
|---|---|---|---|---|---|
| Celery 5.7.0 and Kombu 5.7.0, Redis | Pass at 135 s visibility. Fail at 45 s, with overlapping executions | Fail at 135 s (130.15 s). Pass at 45 s (41.04 s) | **Fail.** Three handler errors pass. A kill followed by errors took four tries | Fail at 135 s (104.13 s to recover). Pass at 45 s with a supervisor deadline | Pass at both visibilities |
| Loco 1.4.0, PostgreSQL | Pass at 1 min reaper age. Fail at 0 min, with overlapping executions | **Fail.** 60.09 s with a 1 s sweep and 62.10 s with a 7 s sweep. A 5 s sweep passed once at 59.13 s | **Fail.** Three handler errors pass. A kill followed by errors took four tries | Pass in the 1 min / 5 s run. 29.76 s to exit and 44.08 s to recover | Pass |
| Laravel Horizon 5.52.0 on Laravel 13.45.0, Redis | Pass at 135 s lease / 125 s timeout. Fail at 45 s / 40 s | Fail at 135 s (130.39 s). Pass at 45 s (40.13 s) | Pass with three errors, and with one kill and two errors | Fail at 135 s (102.38 s to recover). Pass at 45 s with a supervisor deadline | Pass at both leases |
| Symfony Messenger and Doctrine transport 8.2.0, PostgreSQL | Pass | Pass (24.00 s) | **Stock fails** with one kill and three errors. **Adapter passes** with one kill and two errors, and with three consecutive kills | Pass with supervisor deadline (29.39 s to exit, 23.99 s to recover) | Pass |
| Laravel Rust 0.1.4, PostgreSQL | Pass | Pass in the measured run (59.10 s). The fixed 60 s lease leaves no margin for polling near the deadline | Pass with three errors, and with one kill and two errors | Pass with supervisor deadline (29.42 s to exit, 45.09 s to recover) | Pass |
| Apalis 1.3.0 / apalis-postgres 1.2.0, PostgreSQL | Pass | Pass (9.96 s) | **Stock fails** after three consecutive kills (fourth execution). **Adapter passes** and records terminal `Killed`. Stock passed with three errors or one kill and two errors | Pass with supervisor deadline (29.39 s to exit, recovery in 0.19 s from replacement launch) | Pass |
| River 0.51.2, PostgreSQL | Pass | **Fail** (133.78 s) | Pass with three errors. A 25 s lease run also passed with one kill and two errors. Terminal state is `discarded` | Pass with 25 s soft stop (25.39 s to exit, recovery in 0.25 s from replacement launch) | Pass |

The recovery figures use the completion timestamp of a separate readiness probe handled by the replacement. The logs also give time from replacement container launch, a conservative bound that includes boot. In the two shutdown runs where the interrupted job started ahead of the readiness probe, the table uses launch time.

### Celery on Redis

On Python 3.14.10, use prefork concurrency 1, `worker_prefetch_multiplier=1`, `task_acks_late=True`, `task_reject_on_worker_lost=True`, `worker_cancel_long_running_tasks_on_connection_loss=True`, and a 125 s worker execution limit for the 120 s fixture. Set Kombu `unacked_restore_interval=1` and `unacked_restore_throttle=1` to scan once per second. Set `visibility_timeout` consistently on the broker, result backend and app. Use two explicit retries with 2 s delay and a Redis result backend to observe terminal failures. This reproduces both sides of the fixed lease. The 45 s run redelivered before the first attempt finished. With 135 s, a healthy attempt finished once and a dead process group's unacknowledged message remained invisible beyond the 60 s budget. Late ACK preserves the message, the worker-lost setting allows a surviving parent to reject a child process's delivery, and connection-loss cancellation acts inside a surviving worker. Redis ACK emulation has no per-attempt lease renewal in the pinned Kombu transport. Broker redelivery also does not increment Celery's explicit retry header. [Celery Redis guide](https://docs.celeryq.dev/en/v5.7.0/getting-started/backends-and-brokers/redis.html#visibility-timeout), [Kombu Redis transport](https://github.com/celery/kombu/blob/v5.7.0/kombu/transport/redis.py), [Celery task request](https://github.com/celery/celery/blob/v5.7.0/celery/worker/request.py).

Warm SIGTERM drained an 8 s job without consuming the waiting job. The supervisor enforces the deadline because `worker_soft_shutdown_timeout=30` only governs Celery's soft shutdown stage. The first short-lease run exceeded the 30 s stop limit by 0.098 s with the original supervisor timing. The repeat gave the supervisor time to deliver SIGKILL and exited after 29.31 s, with recovery 15.01 s after readiness. [Worker shutdown stages](https://docs.celeryq.dev/en/v5.7.0/userguide/workers.html#worker-shutdown).

Evidence: [long lease](logs/celery-135.log), [short lease](logs/celery-45.log), [mixed attempts](logs/celery-mixed.log), [short-lease shutdown repeat](logs/celery-shutdown-45.log).

### Loco PostgreSQL

On Rust 1.100.1, use the PostgreSQL provider, `num_workers=1`, `poll_interval_sec=1`, `max_retries()=2`, and `retry_backoff()=2s` (2 s then 4 s). At `reaper.age_minutes=1`, the job heartbeat runs every 15 s. The reaper's minimum positive whole-minute age leaves no margin when a worker is killed just after a heartbeat. Even `reaper.interval_seconds=1` missed 60 s. Age 0 produced a second execution after 1.27 s. Only the error path increments the framework retry count. Reaping a killed attempt leaves that counter unchanged. The SIGTERM wrapper calls the public `Queue::shutdown()` and drains until the supervisor deadline. [Reaper settings](https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/config/queue.rs), [worker heartbeat and retries](https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/bgworker/sql.rs), [PostgreSQL reaper](https://github.com/loco-rs/loco/blob/34fe822243e8dff5420ac1afdde893e165e99b64/src/bgworker/pg.rs).

Evidence: [1 min / 5 s](logs/loco.log), [1 s sweep](logs/loco-reaper-1s.log), [7 s sweep](logs/loco-reaper-7s.log), [0 min age](logs/loco-reaper-0m.log), [mixed attempts](logs/loco-mixed.log).

### Laravel Horizon on Redis

On PHP 8.5.13 with phpredis 6.3.0, use actual `artisan horizon`, one process, `balance=false`, `tries=3`, `backoff=2`, `sleep=1`, `block_for=1`, `fast_termination=false`, and the PostgreSQL failed-job provider. The 135 s `retry_after` / 125 s Horizon `timeout` profile passed the long job and missed both crash recovery deadlines. The 45 s / 40 s profile met recovery, and its worker timeout killed the healthy attempt before it finished. Horizon documents that the supervisor timeout must exceed the job timeout and be several seconds shorter than Redis `retry_after`. Killed reservations count toward the three total tries. [Horizon job timeout](https://laravel.com/php/docs/13.x/horizon#job-timeout), [Redis Queue implementation](https://github.com/laravel/framework/blob/v13.45.0/src/Illuminate/Queue/RedisQueue.php).

Evidence: [long lease](logs/horizon-135.log), [short lease](logs/horizon-45.log), [mixed attempts](logs/horizon-mixed.log).

### Symfony Messenger Doctrine transport

On PHP 8.5.13 with DBAL 4.6.0, use `redeliver_timeout=25`, stock `messenger:consume --keepalive=5 --sleep=1`, and PCNTL with the command's default signals, including SIGALRM. Use a Doctrine failure transport and retry strategy `max_retries=2`, `delay=2000` ms, `multiplier=1`, `jitter=0`. Doctrine keepalive extends `delivered_at` independently of the handler runtime. A hard-kill redelivery reuses the envelope without adding a retry stamp. The `--durable-attempts` adapter atomically claims one of three starts in PostgreSQL before doing work and throws `UnrecoverableMessageHandlingException` on the third error or on receipt after the third crash. The next worker can persist failure after the third crash without starting the job a fourth time. The supervisor terminates a stuck worker's group by 30 s. [Messenger retries and keepalive](https://symfony.com/doc/8.2/messenger.html), [Doctrine lease update](https://github.com/symfony/doctrine-messenger/blob/v8.2.0/Transport/Connection.php), [retry listener](https://github.com/symfony/messenger/blob/v8.2.0/EventListener/SendFailedMessageForRetryListener.php).

Evidence: [stock settings](logs/messenger.log), [stock mixed attempts](logs/messenger-mixed.log), [adapter mixed attempts](logs/messenger-durable-mixed.log), [adapter after three kills](logs/messenger-durable-crash-budget.log).

### Laravel Rust PostgreSQL queue

On Rust 1.100.1, the published 0.1.4 crate builds with `database-postgres`. Use `queue:work database --concurrency=1 --sleep=1`, `tries=3`, `backoff=2.seconds()`, and a 125 s probe timeout. The driver renews reservations every 15 s and makes them eligible again after a fixed 60 s lease. It counts attempts when claiming the reservation. Its supervisor needs a group-kill deadline for an unfinished job. The 59.10 s measurement is within 60 s from a worker completing the readiness probe, while it took 60.28 s from launch. A replacement already polling when a hard kill follows a heartbeat has little time to spare. [Queue documentation](https://laravel.com/rust/docs/queues), [published queue driver source](https://docs.rs/crate/laravel-rust-queue/0.1.4/source/src/queue/driver.rs), [database reservations](https://docs.rs/crate/laravel-rust-queue/0.1.4/source/src/queue/database.rs).

Evidence: [stock settings](logs/laravel-rust.log), [mixed attempts](logs/laravel-rust-mixed.log).

### Apalis PostgreSQL

On Rust 1.100.1, set `heartbeat_interval=1s`, `missed_heartbeats=10`, `batch_size=1`, worker concurrency 1, PostgreSQL pub/sub, and a 125 s worker timeout. Use task `max_attempts(3)` and retry middleware `retries(2)` with 2 s backoff. A SIGTERM future goes to `Worker::run_until`. The reaper increments the persisted attempt number but sets orphaned jobs back to `Pending`. The fetch query applies the attempt limit to `Failed` rows, so a third kill still permits a fourth execution. Enable `--durable-attempts` to gate work with the atomic start counter and return `AbortError` when exhausted. Apalis records that terminal outcome as `Killed`. The benchmark implementation should persist the Report's `failed` state for that outcome. [Published configuration](https://docs.rs/crate/apalis-postgres/1.2.0/source/src/config.rs), [orphan query](https://docs.rs/crate/apalis-postgres/1.2.0/source/queries/backend/reenqueue_orphaned.sql), [fetch query](https://docs.rs/crate/apalis-postgres/1.2.0/source/migrations/20260902075949_remove_pl_in_get_jobs.sql).

Evidence: [stock settings](logs/apalis.log), [mixed attempts](logs/apalis-mixed.log), [stock after three kills](logs/apalis-crash-budget.log), [adapter after three kills](logs/apalis-durable-crash-budget.log).

### River

On Go 1.27.4 and pgx 5.13.0, use one worker, `MaxAttempts=3`, and a 2 s retry policy. `JobTimeout=125s` and `RescueStuckJobsAfter=125s` used the smallest rescue age accepted at that execution limit. Source requires the rescue age to be at least the client timeout, the docs recommend a larger value, and the rescuer also checks the worker's effective timeout. Lowering only the timeout at the individual worker level therefore retains the same trade-off for a 120 s report. The rescuer sweeps every 30 s. For graceful shutdown use `Client.Stop` on SIGTERM and `SoftStopTimeout=25s`. The synthetic handler cooperates with context cancellation, allowing an immediate retry on the replacement after shutdown. The forced hard-kill case still waits for the rescuer. [River configuration and stop](https://github.com/riverqueue/river/blob/v0.51.2/client.go), [rescuer code](https://github.com/riverqueue/river/blob/v0.51.2/internal/maintenance/job_rescuer.go).

Evidence: [healthy / crash / retries](logs/river.log), [soft stop](logs/river-shutdown.log), [mixed attempts](logs/river-mixed.log). The baseline log ends with an infrastructure error in shutdown because a concurrent build replaced its image tag. Its preceding observations are intact. The separate shutdown run completed both subcases. The runner now retains the built image ID for its entire run.

## Recommendation

Reopen the fixed-lease choices for the report workers in Celery, Horizon and River. Also reopen Loco 1.4.0 unless its supported reaper accepts a sub-minute age and its reaped attempts count toward the retry budget. Prefer a maintained PostgreSQL or Redis queue with renewable leases and a persisted retry budget. For Django and FastAPI, prototype Dramatiq on Redis next. Its broker exposes heartbeat expiry and maintenance frequency separately, and Redis documents a short recovery test with both tuned. Validate its attempt budget and shutdown behavior before adopting it. [Dramatiq Redis broker options](https://dramatiq.io/reference.html#dramatiq.brokers.redis.RedisBroker), [Redis integration](https://redis.io/docs/latest/integrate/dramatiq/).

Keep Messenger and Apalis as candidates with the tested attempt guards. Keep Laravel Rust's built-in PostgreSQL queue as a candidate with the 60 s boundary called out for compliance. Preserve the PostgreSQL unique-key guard in all implementations regardless of the queue.

## Reproduce

Run from the repository root with Docker and Python 3. The harness installs dependencies inside its images. Each run uses an isolated Docker network, PostgreSQL 18.7 on tmpfs, and Redis 8.12.0 on tmpfs for the Redis queues. No service ports are published. One CPU of quota per container and single-job workers keep probes light. Images and Docker build cache may stay. The runner removes the named containers, attached anonymous volumes and network in `finally`.

```sh
python3 prototype-queue-recovery/run.py celery --visibility 135
python3 prototype-queue-recovery/run.py celery --visibility 45
python3 prototype-queue-recovery/run.py loco --kill-delay 15.5 --reaper-interval 5
python3 prototype-queue-recovery/run.py horizon --visibility 135
python3 prototype-queue-recovery/run.py horizon --visibility 45 --execution-timeout 40
python3 prototype-queue-recovery/run.py messenger --visibility 25
python3 prototype-queue-recovery/run.py laravel-rust --kill-delay 15.5 --recovery-wait 85
python3 prototype-queue-recovery/run.py apalis --recovery-wait 45
python3 prototype-queue-recovery/run.py river --visibility 125 --recovery-wait 185
python3 prototype-queue-recovery/run.py river --visibility 125 --river-soft-stop 25 --only shutdown
python3 prototype-queue-recovery/run.py messenger --visibility 25 --durable-attempts --only crash-budget
python3 prototype-queue-recovery/run.py apalis --durable-attempts --only crash-budget --recovery-wait 35
```

Use `--visibility 25 --execution-timeout 25 --only mixed` for River's short-lease retry run. Run `--only mixed` for one killed start followed by handler errors and `--only crash-budget` for three kills of a long-running job on Messenger or Apalis. The configuration and unique Docker run name are at the start of each log. The runner emits separate verdicts for the ordinary-error retry and both shutdown subcases, and records the failure transport, result backend or failed row where applicable.

The fault test starts each worker under `setsid` and sends SIGKILL to the entire process group after the committed effect. Replacement workers run in distinct containers. The healthy case has a second active worker competing for the same job. The shutdown test sends SIGTERM to the worker leader, immediately enqueues a waiting job, and checks an 8 s drain and a 120 s interrupted attempt. In the final harness the supervisor begins group kill after roughly 29 s so polling and delivery can complete by the 30 s deadline. For idempotence, one transaction inserts a unique effect row and increments a separate counter only if that insertion succeeds. A redelivery hits the conflict path, and the check compares the counter with the row count.

This is a queue probe on an unloaded test workload. It does not exercise the Report CSV, the application-level 120 s execution deadline at the exact boundary, the application latency targets, or durability during a broker/database outage. Native execution limits above 120 s give the 120 s synthetic job time to publish its result.
