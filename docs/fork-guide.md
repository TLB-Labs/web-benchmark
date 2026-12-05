# Fork guide

An implementation is one codebase. An entry pins that implementation's framework and runtime. The platform discovers entries under `implementations/<implementation-id>/entries/<entry-id>/entry.yaml`. Adding an entry there needs no central registration. Use the [entry manifest schema](../platform/src/wb/schemas/entry-v1.schema.json) for the fields and the [glossary](../GLOSSARY.md) for the shared terms.

## Start from a clean checkout

Clone your fork and run the following from its root on Linux amd64 with system Python 3.12 or newer. Keep this shell for the rest of the guide.

```sh
mkdir -p "$HOME/.cache"
wb_scratch="$(mktemp -d "$HOME/.cache/wb-fork.XXXXXX")"
wb_tools="$wb_scratch/tools"
python3 platform/scripts/bootstrap.py "$wb_tools"
export PATH="$wb_tools/bin:$PATH"
export UV_PYTHON="$wb_tools/python/bin/python3.14"
export UV_PYTHON_DOWNLOADS=never PYTHONTZPATH=""
export UV_CACHE_DIR="$wb_scratch/uv" WB_STATE_DIR="$wb_scratch/state"
install -d -m 0700 "$WB_STATE_DIR"
wb() { uv run --locked --project platform wb "$@"; }
wb contract validate
wb contract pin
wb manifest validate
```

Use a private state directory outside the checkout on a disk with room for OCI archives, snapshots and logs. For the local lifecycle, use the [benchmark host runtime setup](../platform/README.md#runtime) for Docker's containerd image store, cgroup settings and one-time slice authorization. Run `wb provision` as the operator to check the host and stage service images. The runtime shares fixed loopback ports across checkouts. If you lack the benchmark host, use the [GitHub-hosted smoke workflow](../.github/workflows/platform.yml), which uses the Actions-only `--ci-no-slice` option.

## Write the implementation and entry

Put the shared code and dependency manifests under `implementations/<implementation-id>/`. Keep runtime-specific Dockerfiles, staging scripts, manifests and source records beside their entry. Set `implementation` and `id` to match their directory names. Manifest paths are relative to the checkout root. Quote versions and other strings that YAML could parse as numbers or dates.

- **Contract and mappings.** Copy the version and SHA-256 from `wb contract pin` into `contract`. Implement the [OpenAPI contract](../contract/openapi.yaml) and [behavioural rules](../contract/behaviour.md). Use the [coverage map](../contract/coverage.yaml) to find the operations and cases. Map the [canonical schema](../schema/README.md), including bigint identities, organisation ownership and composite foreign keys. Keep public ID, money and timestamp representations and transaction boundaries consistent with the contract. The platform owns business migrations and indexes. The implementation owns mappings and queries.
- **Bookkeeping.** Declare an idempotent one-shot argv in `bookkeeping.command`. It runs with preparation credentials after canonical migrations. Declare its migration inputs, schema-qualified bookkeeping tables and sequences (including identity sequences), and any dedicated queue schema with its exact extensions. If you use row-level security, declare the reviewed SQL file and affected tables and apply that file in the bookkeeping command. The platform checks drift before snapshotting and the suite checks again after exercising the entry. Disable startup migrations, schema sync and seeding. Runtime credentials have data access and no DDL grant. With no bookkeeping of your own, use a successful no-op argv and empty declarations.
- **Pins and build.** Pin the framework, runtime components and build tools, and commit the dependency manifests and locks. For releases give the exact version, origin and artifact SHA-256. A published release is `stable` unless upstream designates that release a prerelease, which makes it `beta`. Cite the release-specific evidence. For `dev`, record the upstream repository, tracked ref, full commit and staged-source SHA-256. A generic prerelease classifier or a `0.x` version alone leaves a published release stable. Declare the production features, groups, tags, build args and named image targets and roles. Pin Dockerfile base images to their Linux amd64 manifest digests and declare them in `build.baseImages`. Commit a TOML artifact lock with `[artifacts]` mapping repo-relative paths to SHA-256 hex strings. An empty table is enough if there are no extra artifacts to stage. If staging is needed, put an idempotent `stage.py` beside the manifest so the [CI workflow](../.github/workflows/platform.yml) can run it too. The build runs with its network disabled. See the [build and entry preparation notes](../platform/README.md#preparing-an-entry).
- **Commands and bindings.** Set foreground web and worker argv, the web stop signal, the nginx transport and the services used. Use shared nginx from the [service lock](../platform/services.lock.toml) and compute `images.nginx.configRevision` for `http` or `fastcgi` as shown in the [platform guide](../platform/README.md#preparing-an-entry). nginx listens at `127.0.0.1:18080`. Run one web listener or supervisor per allocation on the assigned upstream port (HTTP 18081 or FastCGI 19000). Declare bindings per role and map them into native settings. Use `WB_LISTEN_HOST` and `WB_LISTEN_PORT`, `WB_DATABASE_URL`, and `WB_REDIS_URL` if enabled. For S3, use `WB_S3_ENDPOINT`, `WB_S3_REGION`, `WB_S3_BUCKET`, `WB_S3_ACCESS_KEY_ID`, `WB_S3_SECRET_ACCESS_KEY` and `WB_S3_FORCE_PATH_STYLE`. Keep SDK checksum defaults. Declare the business clock adapter for `WB_BUSINESS_NOW`, which is used only for overdue evaluation. Declare literal, frozen and secret settings as appropriate. Inject secrets via the environment. Keep tokens, credentials and bodies out of logs.
- **Readiness and jobs.** Serve `GET /_bench/live` and `GET /_bench/ready` through nginx with `204`, or `503` from readiness while dependencies are unavailable. Probes do no business writes and enqueue no jobs. Each worker writes `WB_WORKER_READY_FILE` via atomic rename when it can take work and handles SIGTERM. Declare the queue backend, names, enqueue guarantee and attempt guard. Its read-only inspection command returns `queued`, `running`, `scheduled_retries` and `terminal_failures` counts for each declared queue. For an unfinished implementation without jobs, use `queue: null`, empty worker maps (also in each allocation), and `queueInspect: {bindings: [], settings: {}}`. PostgreSQL and S3 remain enabled.
- **Profile and source record.** Declare `idiomatic-production` with rules revision `'1'` and all three allocations (`baseline`, `core-scaling`, `memory-scaling`). Start with pending review and `frozen: null` for each allocation. Keep a `SOURCE.md` and reference it as `sourceRecord`. Prefer upstream production defaults and cite versioned docs or released source for persistence, security, files, jobs and deployment. Explain settings, gaps filled by entry code or dependencies, departures from defaults, security-driven raises, and known limitations. The [Go net/http source record](../implementations/go/entries/net-http/SOURCE.md) shows the level of detail. Declare the reviewed maintained source, migrations, authored configuration and shared files under `sourceFiles`.

Keep the build context scoped to your implementation, with the review record outside it. End the context's `.dockerignore` with the two [metadata patterns used by Go](../implementations/go/.dockerignore) so editing `review` leaves the build key intact. Keep `entry.yaml` out of `sourceFiles` so the reviewed input digest uses the resolved manifest with its review block omitted.

## Build and exercise Small

Set `wb_entry` to your manifest. Validation should count your entry as well as the entries already in the checkout. The staging command is only needed if you wrote a staging script.

```sh
wb_entry=implementations/my-framework/entries/my-runtime/entry.yaml
wb manifest validate
if [ -f "${wb_entry%/*}/stage.py" ]; then
  uv run --locked --project platform python "${wb_entry%/*}/stage.py"
fi
wb build "$wb_entry"
wb prepare "$wb_entry" --allocation baseline --scale small --revision 2
wb start "$wb_entry" --allocation baseline --scale small --revision 2
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18080/_bench/ready
```

`build` verifies staged inputs and records the OCI digests. `prepare` migrates, runs bookkeeping and checks for drift, then loads and verifies Small and snapshots the offline volumes with empty queues. Use a real Small snapshot for compliance. The `--smoke` flag on `prepare` and `start` selects an empty fixture. `start` verifies the restore and readiness and, on the benchmark host, reads back effective resource limits. The ready probe should print `204`. Select diagnostic cases for a first pass through the [Small compliance suite](../compliance/README.md).

```sh
uv run --locked --project platform pytest compliance -q --wb-diagnostic \
  -k 'test_live_and_ready or test_founder_registration' \
  --wb-evidence "$WB_STATE_DIR/compliance.json"
# Run this even if pytest fails.
wb stop
```

Choose cases that exercise the operations you have implemented. A readiness-only stub should pass readiness and fail the business case. Keep the redacted report, start from a fresh restore for each invocation, and use `wb stop` to drain and remove the running containers and slice. Use `wb reset` if you need to restore the same verified baseline to offline volumes before starting. For a partial entry in hosted CI, list implemented operation IDs one per line in `compliance-scope.txt` beside the manifest and disclose the unimplemented operations in the source record. Remove that file when the implementation is complete.

## Tune, freeze and qualify

Register the baseline and upstream-supported candidates in `tuning.idiomatic-production` for each allocation. Keep the combined web, worker and inspection pools within `postgresqlMaxConnections`. Use `wb dataset generate` for the pinned official dataset bundle and `wb dataset verify` to check a running restore. Tuning prepares shared snapshots from the bundle as needed. See the [dataset commands](../platform/README.md#dataset-scales). On the idle benchmark machine with confirmed generator calibration, run `wb tune` and then `wb freeze` for each allocation using the [equal tuning procedure](../platform/README.md#equal-tuning-and-freeze). The same budget allows up to 12 configurations per entry and allocation. Keep the sweep and exact build receipt and OCI archives, and commit each generated `tuning/<implementation>/<entry>/<profile>/<allocation>.json` receipt.

From a clean commit with those receipts, build or restore the retained images and prepare and start a fresh Small revision 2 attempt for each allocation on the idle benchmark machine. Run `wb compliance`, retain its verdict and evidence, then run `wb stop`. Every required case and the schema checks must pass for that frozen configuration. Scope filters, diagnostic results and hosted smoke do not qualify. Record failures. The [compliance guide](../compliance/README.md#qualification-evidence) explains the one documented infrastructure retry and how to retain or invalidate evidence.

Have the applicable reviewer assess the exact frozen inputs, locks, deployment, gap fillers, sweep and evidence against the primary sources. First-release entries use review kind `independent-agent`, with an agent who authored neither the implementation nor the tuning. The schema also accepts `human`. Record the reviewer, date, reviewed entry revision, profile, rules revision, per-allocation reviewed input SHA-256, findings and challenge links in `review` and its linked record. Use the reviewed input digest from the qualification evidence to bind both to the same inputs. Resolve or disclose findings and obtain a passed review before an official run.

## Benchmark, publish, verify and replay

Use the [campaign procedure](../platform/README.md#campaigns) on the idle benchmark host with the selected official dataset revision and confirmed calibration. Use `wb campaign plan` and `wb campaign run --resume` (the `wb benchmark` spelling also works) with entries that have qualifying Small evidence and passed review. The [pilot record](pilot/2026-12-05-part-3.md) shows Enterprise revision 2 preparation, checked restores and Small compliance on the benchmark host. Keep the sealed campaign, attempt evidence and exact deployed inputs.

Follow the [result publication runbook](../platform/results.md) to gather `wb collect deployment` evidence, turn campaign evidence and reviewed prices into a `wb report`, and use `wb publish` with the official run, freeze, review and qualification receipts. Commit the Git manifest and catalog that point to the verified immutable assets. In a separate locked checkout, use `wb verify` to check the publication and recompute its summaries. Use `wb replay --prepare-only` from the pinned harness commit to reconstruct the selected attempt's workload from its pinned dataset. Execution replay additionally needs the pinned images, a prepared snapshot and k6 tools. It creates a new attempt with its own evidence.

## Add a runtime or channel

Add another manifest under the same implementation and reuse its source. Pin the new framework or runtime and declare its own build, commands, settings, source record, tuning and review. Keep prior pins and their evidence traceable. For a re-pin, record the old and new pins, upstream changes, reason and date. Obtain fresh review and compliance, repeat tuning for performance-affecting changes, and run a fresh official campaign for the new pin. Only reuse tuning if review demonstrates identical deployed inputs.

For a gap, name the missing behaviour or production capability in the source record, cite the upstream evidence, explain any workaround and link the affected cases or issue. List a pending or non-qualifying pin in your fork's entry inventory with its exact pin, runtime, channel, review status and evidence or reason. Keep it outside official comparisons until it qualifies and passes review.
