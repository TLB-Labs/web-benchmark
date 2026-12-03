# Laravel Go queue, storage and schema prototype

Throwaway evidence for [#87](https://github.com/TLB-Labs/web-benchmark/issues/87) and the [Laravel Go amendment](https://github.com/TLB-Labs/web-benchmark/issues/31#issuecomment-7376098098). The prototype uses the foreground Laravel worker, the native storage disk, the AWS SDK fallback, and the Laravel model and query APIs against the full canonical schema.

## Pins

- The Laravel Go starter release is `laravel/go v0.1.1` at `37f23314e35af2cbd8ee928cb2bb922aaa2207ce`. The linked module is `go.laravel.com v0.1.1` at `f4620ed7a36346886f0d6c09e8a3aaf1cf951538`. The compiled binary identifies Go 1.27.4, pgx 5.12.0 and S3 1.117.1. The module checksum matches `h1:FEAKCYOahIaA7Ob+GMe+q3+euwp3zcVm5lHYQXRWDws=`. The downloaded module ZIP hashes to `dc13cb2d0f7faddc6bcd58419bf2acfb8dbe25f795062ce6671480a3cf863ff7`, which corrects the ZIP checksum in the amendment's research note. [Starter release](https://github.com/laravel/go/releases/tag/v0.1.1), [module origin](https://proxy.golang.org/go.laravel.com/@v/v0.1.1.info), [checksum database](https://sum.golang.org/lookup/go.laravel.com@v0.1.1), [go.sum](go.sum)
- PostgreSQL 18.7 comes from the [platform service lock](../platform/services.lock.toml). At the base commit that lock contains PostgreSQL only. The prototype uses the RustFS 1.0.7 linux/amd64 manifest digest from the previous storage probe, `sha256:d56a18b722567850f35bb11f9767d145809e5a98548d4fd3b20fd77318db8774`. [RustFS pin evidence](https://github.com/TLB-Labs/web-benchmark/blob/task/s3-clients/task-s3-clients/logs/rustfs-manifests.log)

## PostgreSQL queue

Run `queue:work --concurrency=1 --sleep=1 database` with one worker replica. Keep the 60 s lease, 15 s heartbeat, `Tries=3`, unset `RetryFor`, 2 s backoff and 120 s Report timeout. The healthy probe starts a second worker for the same queue to witness the first worker's continued ownership beyond the original lease. A replacement worker demonstrates readiness by processing a separate sentinel before redelivery. For shutdown, the harness acts as the platform supervisor and begins process-group SIGKILL at 29.8 s to fit the 30 s limit. A second shutdown probe lets the active job finish and checks that the newly free slot stays idle. [Laravel worker](https://github.com/laravel/go-framework/blob/v0.1.1/queue_commands.go#L98-L192), [lease contract](https://github.com/laravel/go-framework/blob/v0.1.1/queue/driver.go#L8-L32), [run log](logs/run.log)

| Probe | Witness and result |
| --- | --- |
| Healthy near 120 s | One handler start and one publication in 118.015 s. PostgreSQL showed the lease renewed past the original expiry while the competitor was working the same queue. |
| 120 s deadline | A 122 s synthetic handler hit the 120 s context deadline, the job was released with backoff, and the Report had no publication or terminal notification. |
| Early SIGKILL | The first worker was killed after the Report's first claim and before the effect. The replacement executed attempt two 60.043 s after readiness and published once. |
| SIGTERM and group SIGKILL | The sentinel stayed unreserved on the stopped worker, which exited after 29.801 s. The replacement handled the sentinel and re-executed the interrupted Report 46.035 s after readiness. The short drain case confirmed intake remained stopped after the active slot freed. |
| Stock final settlement | A PostgreSQL `SHARE` lock on `failed_jobs` blocked the first failure-recording statement, a delete of a prior failure for the same job ID. The active `jobs` row had already disappeared. SIGKILL left no reservation, failure row or terminal Report notification, including after replacement readiness. |
| Three killed starts and atomic settlement | PostgreSQL and the handler traces recorded attempts 1–3. Reservation 4 went straight to terminal settlement. A lock on the `failed_jobs` insert let the harness kill that worker after the transactional reservation delete. An independent connection still saw the reservation. Reservation 5 repeated settlement 60.046 s after readiness and committed one failed-job row, one failed Report at attempt 3 and one terminal notification. Neither settlement reservation entered the handler. |
| Effect committed before ACK | The harness verified the committed effect and the live reservation before SIGKILL. Report replay retained one publication and one terminal notification. Notification replay retained two recipients and two ordered events per recipient, from one batch. File deletion replay succeeded on the missing object. Each replay used attempt two and acknowledged the reservation. |

Use the PostgreSQL queue with the `queue.Failer` extension. The adapter delegates push, reservation, renewal, release and successful acknowledgment to Laravel. On permanent failure it matches the active job's queue, exact payload and reservation attempt, then deletes the reservation, records the failed job and conditionally transitions the Report with its terminal notification in one PostgreSQL transaction. The failure hook is redundant for those effects after the atomic commit. A crash before commit leaves the lease available for recovery. The framework skips its own failure insert when `Failer` handles terminal removal. [Adapter](queue.go), [extension](https://github.com/laravel/go-framework/blob/v0.1.1/queue/driver.go#L109-L132), [stock worker settlement](https://github.com/laravel/go-framework/blob/v0.1.1/queue/worker.go#L207-L253), [stock failure recording](https://github.com/laravel/go-framework/blob/v0.1.1/queue/failed.go#L75-L89)

For the entry, bind each Report to its dispatched job and preserve the transaction guard on both the current reservation and Report attempt. Set the deadline from the worker's real-time context and evaluate it again in PostgreSQL after taking the locks. Keep the controllable business clock out of lease and attempt timing. A finished Report is an idempotent replay. Preserve the immutable command ID and recipient as notification deduplication keys and treat deleting a missing object as success. Disclose the after-commit enqueue gap and the adapter's dependency on the v0.1.1 envelope and queue table. The public `Reserved` interface exposes payload and attempt, with no row ID. Re-check that mapping and the atomic fault case on any re-pin. [Laravel enqueue boundary](https://github.com/laravel/go-framework/blob/v0.1.1/queue/queue.go#L360-L379), [reservation source](https://github.com/laravel/go-framework/blob/v0.1.1/queue/database.go), [payload source](https://github.com/laravel/go-framework/blob/v0.1.1/queue/payload.go#L15-L38)

## S3 against RustFS

Both paths round-tripped 17, 1,048,577 and 10,000,000 bytes with equal SHA-256. For the two larger objects the proxy held back bytes after 64 KiB until the caller consumed 4,096 bytes. This witnesses a streamed GET. Both paths deleted the object, accepted deletion of a key that had never existed and returned 404 on HEAD of the deleted key. [Native wire evidence](logs/storage-native.log), [SDK wire evidence](logs/storage-sdk.log)

- **Native disk.** `WriteStream` sent the 10,000,000-byte object in two known-length parts of 8,388,608 and 1,611,392 bytes. Its object PUTs use `UNSIGNED-PAYLOAD` and carry no CRC32. The GET sends no checksum mode. [Tagged storage docs](https://github.com/laravel/go-framework/blob/v0.1.1/docs/filesystem.md), [native signing code](https://github.com/laravel/go-framework/blob/v0.1.1/storage/s3.go#L168-L195), [native multipart code](https://github.com/laravel/go-framework/blob/v0.1.1/storage/s3.go#L341-L420)
- **AWS SDK Go v2 S3 1.117.1.** The SDK's default configuration sent each seekable file as a single known-length PUT. RustFS echoed the CRC32, and returned it on GET with checksum mode enabled. The SDK reported a checksum error when the test proxy flipped one response byte. Use `config.LoadDefaultConfig`, `s3.NewFromConfig`, `BaseEndpoint` and `UsePathStyle: true`. [SDK default checksum configuration](https://github.com/aws/aws-sdk-go-v2/blob/config/v1.33.26/config/resolve.go#L186-L223), [S3 fallback probe](storage.go)

Use the SDK fallback for the entry because #87 requires the default SDK checksum behavior as well as byte fidelity and streaming. The native disk's successful multipart transfer leaves a decision for a future re-pin if the native disk gains payload checksum support. Keep the selected path and evidence in the entry's source record.

## Canonical schema

`wb schema apply` installed the full canonical schema. The Laravel migration ran as the preparation role and recorded its queue migration. The model and worker processes ran as the unprivileged runtime role. Both `wb schema check` calls passed with exact declarations for `migrations`, `jobs`, `failed_jobs`, `job_batches` and `job_batch_jobs`, plus the three ID sequences. The harness stages the platform's test manifest with these declarations for the drift command. [Platform schema workflow](../platform/README.md#canonical-schema), [queue migration](https://github.com/laravel/go-framework/blob/v0.1.1/queue/migration.go), [run log](logs/run.log)

- Laravel's model API returned the generated `int64` customer ID `4294967301` and read it back with a null contact name. Both timestamps preserved microseconds and represented the same instant as the input with a nonzero offset. UTC readback was `2026-12-03T05:15:32.123456Z`.
- PostgreSQL rejected the cross-organisation project/customer reference with SQLSTATE `23503` on `projects_organisation_id_customer_id_fkey`. The equivalent same-organisation insert succeeded.
- Two Laravel transactions used `LockForUpdate` on the same work order counter. `pg_stat_activity` and `pg_blocking_pids` showed the waiter blocked on the holder's transaction. It read 1 only after the holder committed its increment from 0, then committed 2.

Keep the canonical schema. Map generated identities with `int64`, nullable values with pointers and timestamps with `time.Time` on UTC connections. Scope operations by organisation and keep the database's composite foreign keys. Use the preparation role for bookkeeping and the unprivileged runtime role for operation. [Laravel models](https://github.com/laravel/go-framework/blob/v0.1.1/docs/models.md), [query locks](https://github.com/laravel/go-framework/blob/v0.1.1/docs/queries.md#pessimistic-locking), [model and lock probes](schema.go)

## Reproduce

Bootstrap the locked Python and uv, then run the harness from the repo root. [Platform toolchain](../platform/README.md)

```sh
set -o pipefail
WB87_LOGS="$(mktemp -d)"
export WB87_LOGS
python3 -u prototype-laravel-go/run.py | tee "$WB87_LOGS/run.log"
```

The runner builds the Go binary in a pinned, CPU-limited Docker container. It uses separate worker process groups, isolated disposable services and Docker-assigned loopback ports, checks the port exclusions and removes its service containers and volumes. The full run takes around four minutes after compilation because the three kills and the settlement kill each consume a 60 s lease. Case names can be passed to rerun selected probes. Individual worker logs and wire traces are in [logs](logs).

The Report fixture exercises timing, PostgreSQL state transitions and notifications using a synthetic object key. The storage check separately exercises actual object bytes. Real Report CSV creation, eligibility evaluation, HTTP and nginx, concurrent offered load and service failover belong to later implementation and compliance work.
