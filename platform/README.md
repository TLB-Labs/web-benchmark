# Platform

On Linux amd64, bootstrap the pinned Python and uv artifacts with the system Python 3.12 or newer. The destination must be new.

```sh
wb_tools="$(mktemp -d)/tools"
python3 platform/scripts/bootstrap.py "$wb_tools"
export PATH="$wb_tools/bin:$PATH"
export UV_PYTHON="$wb_tools/python/bin/python3.14"
export UV_PYTHON_DOWNLOADS=never
export PYTHONTZPATH=""
```

Run from the repository root.

```sh
uv run --locked --project platform wb manifest validate
uv run --locked --project platform pytest platform/tests
```

The [toolchain lock](toolchain.lock.toml) records the Linux amd64 artifact hashes. The uv lock also pins the Python time-zone data distribution. With `PYTHONTZPATH` empty, Python's `zoneinfo` uses that distribution.

## Entry manifests

Place an entry at `implementations/<implementation-id>/entries/<entry-id>/entry.yaml`. Use those same directory names as `implementation` and `id` in the manifest. The [version 1 schema](src/wb/schemas/entry-v1.schema.json) defines the fields. File references are relative to the repository root. Use string keys and quote strings YAML would otherwise interpret as dates or numbers. Each file contains one YAML document without aliases.

Validation checks all manifests under `implementations/`, including misplaced ones. Use `wb manifest validate --root PATH` to check a different checkout. Diagnostics give the manifest path and field location where available. An existing implementations directory may contain zero entries.

Declare the three resource allocations under `idiomatic-production`. Leave the reserved `controlled-sql` and `optimised` keys absent or set them to `null`. Per-allocation replica counts override the process defaults. Entries still being prepared can declare pending review and null frozen values.

## Canonical schema

Start an isolated database using the PostgreSQL image from [the service lock](services.lock.toml). Initialise it with `POSTGRES_INITDB_ARGS="--locale=C.UTF-8 --encoding=UTF8 --auth-host=scram-sha-256"`. The commands use the pinned container's `psql` and `pg_dump` over its local socket. Run from the repository root, or pass `--root PATH` before checking another checkout.

```sh
uv run --locked --project platform wb schema apply --container "$wb_postgres" \
  --database wb --user wb_admin --runtime-role wb_entry
```

Apply once per fresh database, using its preparation role. The command creates the runtime role without login when needed and grants data access. Set its login, password and connection limit separately, or create the unprivileged login before applying. Use the preparation role for the entry's bookkeeping command. Bookkeeping tables and sequences created by that role in `public` inherit runtime data privileges. The runtime role has no DDL privileges in the entry database. Default flags are `--database postgres --user postgres --runtime-role wb_runtime`.

After bookkeeping, check before snapshotting and again after exercising the entry.

```sh
uv run --locked --project platform wb schema check --container "$wb_postgres" \
  --database wb --user wb_admin --runtime-role wb_entry \
  --entry implementations/example/entries/stable/entry.yaml
```

The check compares schema-only dumps against a disposable PostgreSQL database built from the migrations. It preserves owners and grants. Declare each bookkeeping relation and each of its sequences by its exact schema-qualified name, including identity sequences. Bookkeeping declarations cover their table-owned objects such as indexes. An additional schema, extension or other object still appears in the comparison.

In `bookkeeping.rowLevelSecurity`, reference a reviewed SQL file and list the canonical tables it changes in `objects`. The check applies the file to the disposable database and compares the resulting policies, row security flags and table grants exactly. The entry's bookkeeping step applies the same SQL to the entry database. The [version 1 index overlay](../schema/index-overlays/v1.json) is empty. Omitting it from the manifest selects that same empty overlay.

The platform pytest suite uses Docker and a disposable PostgreSQL instance on a loopback port allocated by Docker. It removes the container and its volumes when finished.

## Runtime

Run the lifecycle from the checkout on the benchmark host. The runtime needs local Docker with the systemd cgroup driver, the containerd image store, cgroup v2 and the documented SMT topology. Install slice authorization once from the reviewed checkout as the benchmark operator.

```sh
sudo /usr/bin/python3 -I platform/scripts/install-host-policy.py --user "$(id -un)"
```

The installer writes two root-owned files. It copies the [slice helper](src/wb/runtime/slice_helper.py) to `/usr/local/libexec/wb-attempt-slice` (0755) and writes `/etc/polkit-1/rules.d/49-web-benchmark.rules` (0644). The polkit rule allows only the named operator to execute that exact helper. The helper accepts only `wb` followed by 24 lowercase hexadecimal digits and `.slice`. It creates transient slices with the three fixed allocations and stops matching transient slices. Systemd authorizes the primary transient unit before processing its auxiliary units, so the helper sends an empty auxiliary list. Rerun the installer after changes to the helper or to select a different operator. Removing both installed files revokes this setup.

Run the lifecycle as the operator after installation. `wb provision` checks the installed helper and effective polkit authorization, then probes a temporary slice and container.

```sh
wb provision
wb build implementations/IMPLEMENTATION/entries/ENTRY/entry.yaml
wb prepare implementations/IMPLEMENTATION/entries/ENTRY/entry.yaml --allocation baseline
wb start implementations/IMPLEMENTATION/entries/ENTRY/entry.yaml --allocation baseline
# Stop external arrivals before stopping the attempt.
wb stop
```

`wb provision --stage-only` stages the four Linux amd64 image manifests in [services.lock.toml](services.lock.toml) and verifies the locked k6 archive. Staged k6 is under `bin/` in the runtime state directory. Select that directory with `WB_STATE_DIR` or `--state-dir`. It defaults to `~/.local/state/web-benchmark` and must be owned by the operator, mode 0700, outside the checkout. Put it on the benchmark SSD. It holds private service credentials, OCI exports, offline volume archives, and attempt logs and readbacks. Docker volumes use the local daemon's storage. All six ports (18080, 18081, 19000, 5432, 6379 and 9000) are reserved for the runtime.

`wb reset ENTRY` stops owned processes and restores the chosen snapshot to offline disposable volumes. `wb start` can use those volumes or restore them itself. An interrupted transition leaves its ownership record for `wb stop --skip-drain`. Normal `wb stop` polls the read-only queue inspection for up to 120 seconds, verifies resources after drain, then stops ingress, web and workers. Docker's init forwards signals to each foreground process and reaps children. At the 30-second deadline, SIGKILL to PID 1 tears down the container's private PID namespace, including surviving worker processes. The attempt directory records the exit codes and forced kills.

### Preparing an entry

- Set `images.nginx.image` and `images.nginx.digest` from the services lock. To obtain the configuration revision for either transport, run `uv run --locked --project platform python -c 'from wb.runtime.entry import ingress_revision; print(ingress_revision("http"))'` and use `"fastcgi"` for FastCGI. The revision covers the common template, selected upstream and transport, and the four static problem bodies. The files under [nginx/problems](src/wb/runtime/nginx/problems) are byte-identical copies of the contract's [nginx problems](../contract/nginx-problems), enforced by a test.
- Use digest-pinned Dockerfile base images, staged dependency inputs and the named image targets. The entry's artifact lock is TOML with an `[artifacts]` table mapping repository-relative file paths to SHA-256 hex strings. `wb build` verifies the staged files, stages the declared base manifests, builds with BuildKit's build-step network disabled, and saves an OCI archive with its SHA-256 and manifest and config digests. Local images can be reloaded from verified archives.
- The web argv starts one foreground listener or supervisor at the fixed upstream address. It owns its internal worker sizing. Worker replicas each receive a separate writable ready directory. Write the marker at `WB_WORKER_READY_FILE` via an atomic rename once the worker can accept work. Commands run the manifest argv in full.
- Declare which `WB_*` bindings each role receives. Environment settings resolve literals directly, `frozen` references from the selected allocation's tuning and fixed settings, and secret references from `WB_SECRET_<NAME>` (uppercase with hyphens replaced by underscores). Unfrozen tuning uses its declared baseline. The PostgreSQL role for bookkeeping is separate from the entry runtime role. The runtime role has DML access, no schema creation grant and the allocation's connection limit.
- Queue inspection prints one JSON object keyed by the manifest's queue names. Each value has nonnegative integer `queued`, `running`, `scheduled_retries` and `terminal_failures` counts. Preparation and startup require all four counts to be zero. Drain waits for queued, running and scheduled retry counts to reach zero and leaves terminal-result reconciliation to the measurement harness.
- `wb prepare` applies the canonical migrations and checks for drift after bookkeeping. It then loads the selected dataset scale (Small by default), verifies the dataset and empty queues, runs `VACUUM (ANALYZE)`, and archives the cleanly stopped service volumes. `wb prepare --smoke` prepares the schema and bookkeeping with an empty dataset. Start that fixture with `wb start --smoke`.

Each application container joins the attempt's fresh system slice. The platform records kernel readback from each live container PID before warm-up and after drain, including the effective SMT CPU set, aggregate memory and swap caps, and inherited CPU quota settings. The supporting services have their own fixed resource caps.

### Benchmark-host tests

The normal platform test command runs on hosted PR CI, including deterministic generation and the PostgreSQL and RustFS dataset tests on disposable containers. The two ingress transport fixtures and the full dataset restore use fixed local ports and are opt-in.

```sh
# Full lifecycle on the benchmark host after the one-time policy installation.
WB_RUNTIME_E2E=full uv run --locked --project platform pytest platform/tests/test_runtime_host.py

# Exercise real containers and both ingress transports without system slice authorization.
WB_RUNTIME_E2E=transport uv run --locked --project platform pytest platform/tests/test_runtime_host.py

# Prepare and restore all dataset scales on the benchmark host with scratch space on ext4.
wb_test_dir="$(mktemp -d "$HOME/.cache/wb-dataset.XXXXXX")"
WB_RUNTIME_E2E=full WB_DATASET_E2E=1 uv run --locked --project platform pytest \
  platform/tests/test_runtime_host.py -k test_restore_verified_dataset --basetemp "$wb_test_dir"
```

A partial entry without jobs declares `queue: null`, empty worker maps and an
empty queue-inspection environment. The lifecycle skips queue checks until it
declares a backend and worker. Bookkeeping still runs and schema drift is checked.

## Dataset scales

```sh
uv run --locked --project platform wb dataset generate --scale growth --output /path/to/new/growth-v1
uv run --locked --project platform wb prepare implementations/IMPLEMENTATION/entries/ENTRY/entry.yaml --scale growth
uv run --locked --project platform wb reset implementations/IMPLEMENTATION/entries/ENTRY/entry.yaml --scale growth
uv run --locked --project platform wb start implementations/IMPLEMENTATION/entries/ENTRY/entry.yaml --scale growth
uv run --locked --project platform wb dataset verify
```

Use `small`, `growth`, or `enterprise` for `--scale` on generation, preparation, reset and startup. The runtime keeps a snapshot pointer for each scale and allocation. Start and reset with the same selection used to prepare the snapshot.

Generation writes UTF-8 `COPY` files ordered by primary key, an `objects/` directory keyed by S3 object key, and `manifest.json` with the row hashes, next identity values, object lengths and SHA-256 hashes, and public fixture logins. Run generation into two new directories to compare their manifests. Revision 1 of each scale fixes the business clock at `2026-01-01T12:00:00Z` and starts with no reports or issued tokens. Authentication continues to use the current time.

Run verification against an idle runtime started from the prepared snapshot, before issuing sessions. To verify a standalone load, pass `--container NAME --database DB --user ROLE --manifest PATH` and set `WB_S3_ENDPOINT`, `WB_S3_REGION`, `WB_S3_BUCKET`, `WB_S3_ACCESS_KEY_ID` and `WB_S3_SECRET_ACCESS_KEY` for its private bucket.

Preparation compares two independently generated manifests before loading and keeps the verified `dataset-manifest.json` beside the offline archives. The snapshot receipt records the logical manifest digest, database footprint, shared buffers and physical snapshot ID. `wb reset` checks the archives and restores them to fresh, durable volumes. `wb start` verifies representative rows and objects, database and schema identities, sequences, counters, queue baseline and readiness. Each attempt's `restore.json` records archive sizes, free space and restore-to-ready timings. Time spent waiting between `wb reset` and `wb start` is excluded. See the [dataset revision records](../datasets/README.md) for measured footprints and restore times.

The manifest's `coldStartProbe` contains the Technician login, request path and full expected response. On a disposable PostgreSQL copy used for cold-start setup, `wb dataset probe-token --container NAME --database DB --user ROLE --manifest PATH` returns a fresh bearer using the ordinary 24-hour token rules. Use it before starting the cold-start measurement. The dataset bundle and offline archives contain no bearer.

## Business API contract

From the repository root, lint the [OpenAPI file](../contract/openapi.yaml),
its examples and the [coverage map](../contract/coverage.yaml), or print
the contract pin. The version is the OpenAPI `info.version`. The SHA-256 covers every
normative contract file (`openapi.yaml`, `behaviour.md`, `time-zones.txt` and
`nginx-problems/*.json`): it hashes a `sha256sum`-style listing (`<hex>  <path>\n`
per file, sorted by path). Entry manifests record both in `contract`.

```sh
uv run --locked --project platform wb contract validate
uv run --locked --project platform wb contract pin
```

Both commands accept `--root PATH`. OpenAPI references resolve within the
document. The checks read the nginx problem examples from
`contract/nginx-problems/` and compare the
[time-zone inventory](../contract/time-zones.txt) offline with the default
zone and link names in the pinned Python tzdata distribution. Use the pin's
JSON object for the manifest's `contract` field.

To regenerate the inventory, download the IANA tarball at `[tzdata].url`
in [the toolchain lock](toolchain.lock.toml), then run:

```sh
python3 platform/scripts/contract-time-zones.py /path/to/tzdata2026f.tar.gz > contract/time-zones.txt
```

The script verifies the archive hash and version. It reads the Zone and
Link names from the main region files, `etcetera` and `backward`, adds
`UTC`, excludes `Factory`, and writes one ASCII-sorted name per line.
