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

The check compares schema-only dumps against a disposable PostgreSQL database built from the migrations. It preserves owners and grants. Declare each bookkeeping relation and each of its sequences by its exact schema-qualified name, including identity sequences. Bookkeeping declarations cover their table-owned objects such as indexes. For queue backends with their own schema, declare it under `bookkeeping.excludedSchemas` with the exact list of extensions installed into it. The checker verifies the schema and its extension inventory before excluding them. The `public` schema, including business tables, grants and canonical extensions, remains in the comparison.

In `bookkeeping.rowLevelSecurity`, reference a reviewed SQL file and list the canonical tables it changes in `objects`. The check applies the file to the disposable database and compares the resulting policies, row security flags and table grants exactly. The entry's bookkeeping step applies the same SQL to the entry database.

Every entry uses the [canonical version 2 index overlay](../schema/index-overlays/v2.json). An entry can omit `indexOverlay` or declare `indexOverlay: {version: 2}`. Schema apply and snapshot preparation install the indexes after the migrations, and schema check compares their definitions in the reference dump. The overlay digest is part of the snapshot identity and the deployment and compliance inputs. The logical dataset manifests still describe the same tables and rows.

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

`wb provision --stage-only` stages the four Linux amd64 image manifests in [services.lock.toml](services.lock.toml) and the pinned [k6 runtime image](k6/lock.toml). It also verifies the locked k6 archive. Staged k6 is under `bin/` in the runtime state directory. Select that directory with `WB_STATE_DIR` or `--state-dir`. It defaults to `~/.local/state/web-benchmark` and must be owned by the operator, mode 0700, outside the checkout. Put it on the benchmark SSD. It holds private service credentials, OCI exports, offline volume archives, and attempt logs and readbacks. Docker volumes use the local daemon's storage. All six ports (18080, 18081, 19000, 5432, 6379 and 9000) are reserved for the runtime. Provision, prepare, start, reset, stop and worker control share one host-wide transition lock, even across state directories. A command fails at once if the lock is held, except worker control, which waits up to 120 seconds. `wb build` takes no host lock, so other checkouts can build during an attempt.

`wb reset ENTRY` stops owned processes and restores the chosen snapshot to offline disposable volumes. `wb start` can use those volumes or restore them itself. An interrupted transition leaves its ownership record for `wb stop --skip-drain`. Normal `wb stop` polls the read-only queue inspection for up to 120 seconds, verifies resources after drain, then stops ingress, web and workers. Docker's init forwards signals to each foreground process and reaps children. At the 30-second deadline, SIGKILL to PID 1 tears down the container's private PID namespace, including surviving worker processes. The attempt directory records the exit codes and forced kills.

### Preparing an entry

- Set `images.nginx.image` and `images.nginx.digest` from the services lock. To obtain the configuration revision for either transport, run `uv run --locked --project platform python -c 'from wb.runtime.entry import ingress_revision; print(ingress_revision("http"))'` and use `"fastcgi"` for FastCGI. The revision covers the common template, selected upstream and transport, and the four static problem bodies. The HTTP upstream closes idle keep-alive connections after 4 s, below Uvicorn's and Gunicorn's 5 s default. With `proxy_next_upstream off`, nginx reusing a connection the app server is closing would return an intermittent 502. Entries keep their framework's default keep-alive. The files under [nginx/problems](src/wb/runtime/nginx/problems) are byte-identical copies of the contract's [nginx problems](../contract/nginx-problems), enforced by a test.
- Use digest-pinned Dockerfile base images, staged dependency inputs and the named image targets. The entry's artifact lock is TOML with an `[artifacts]` table mapping repository-relative file paths to SHA-256 hex strings. `wb build` verifies the staged files, stages the declared base manifests, builds with BuildKit's build-step network disabled, and saves an OCI archive with its SHA-256 and manifest and config digests. Local images can be reloaded from verified archives.
- The web argv starts one foreground listener or supervisor at the fixed upstream address. It owns its internal worker sizing. Worker replicas each receive a separate writable ready directory. Write the marker at `WB_WORKER_READY_FILE` via an atomic rename once the worker can accept work. Commands run the manifest argv in full.
- Declare which `WB_*` bindings each role receives. Environment settings resolve literals directly, `frozen` references from the selected allocation's tuning and fixed settings, and secret references from `WB_SECRET_<NAME>` (uppercase with hyphens replaced by underscores). Unfrozen tuning uses its declared baseline. The PostgreSQL role for bookkeeping is separate from the entry runtime role. The runtime role has DML access, no schema creation grant and the allocation's connection limit.
- Queue inspection prints one JSON object keyed by the manifest's queue names. Each value has nonnegative integer `queued`, `running`, `scheduled_retries` and `terminal_failures` counts. Preparation and startup require all four counts to be zero. Drain waits for queued, running and scheduled retry counts to reach zero and leaves terminal-result reconciliation to the measurement harness.
- `wb prepare` applies the canonical migrations, loads and verifies the selected dataset (Small by default), runs `VACUUM (ANALYZE)`, and archives the cleanly stopped PostgreSQL and RustFS volumes. It shares those archives across entries and allocations in the same runtime state. It separately checks each entry's bookkeeping schema, migration records, connection cap and empty queues against the canonical schema before loading data. `wb start` reapplies and checks that bookkeeping on fresh volumes. Use `--smoke` with both commands for an empty dataset.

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

### Worker fault control

The compliance harness uses [WorkerControl](src/wb/runtime/worker_control.py)
on a running disposable attempt. It checks container ownership, signals only
manifest-declared worker containers, and uses the regular 30-second process
group stop path. PostgreSQL, Redis, RustFS and ingress stay running. Replacing
workers uses the same image, argv, environment settings, replica counts and
placement. The platform removes old ready markers first and observes a new
marker for each replacement. Queue observation uses the manifest's read-only
inspection command and validates its output.

On replacement, fault observers may route worker PostgreSQL or S3 traffic
through a loopback forwarding port. Only the dependency port changes. Normal
commands, services, authentication, web requests and queue inspection remain
on their usual paths. Use these observers with disposable compliance
fixtures. They hold successful responses without storing any protocol
contents. Normal lifecycle commands use direct connections.

## Equal tuning and freeze

Register the settings under `tuning.idiomatic-production.<allocation>` in
the entry manifest before measurement. Use the entry's source record to
support the candidates and confirm that every planned combination respects
the allocation, including the aggregate PostgreSQL connection limit.
An explicit empty `stages` object registers a baseline-only sweep.

```yaml
knobs:
  web-threads: {unit: threads, baseline: 6, candidates: [12, 24]}
  db-pool: {unit: connections, baseline: 10, candidates: [16]}
stages:
  web: [{web-threads: 12}, {web-threads: 24}]
  database: [{db-pool: 16}]
  interactions: [{web-threads: 6, db-pool: 16}]
trials: []
frozen: null
```

The baseline uses each knob's `baseline`. The executor carries the best
eligible configuration through four stages in order. It applies up to
three `web`, three `database`, three `workers` and two `interactions`
overrides to the carried values. Each override in the first three stages
sets one knob. Interactions may set several knobs. Override values must
appear in their knob's registration and bind to a web or worker
environment setting. Repeated configurations reuse their measurements.
The budget is at most 12 distinct configurations per entry and allocation.

Run `uv run --locked --project platform wb tune-plan` to estimate machine-hours
for every registered sweep. Use `--entry` and `--allocation` to filter the
roster. This command reads registrations without starting the benchmark.

On the idle benchmark machine, use a clean commit, confirmed generator
calibration, the official Growth or Enterprise dataset bundle,
and the same workload seed across the entries being
compared. Use a private output directory on the benchmark NVMe and the same
runtime state directory across sweeps. The sweep prepares the shared archives
and bookkeeping delta on demand.

Run the whole roster in one operator session with `wb tune --all`. For a
subset, repeat `--sweep ENTRY_MANIFEST ALLOCATION`. Both modes keep each sweep
under `OUTPUT/IMPLEMENTATION/ENTRY/ALLOCATION` and run one calibration recheck
for the session. Repeat the command to skip completed sweeps and resume the
first incomplete sweep. A new invocation performs a new recheck before
measuring. After a reboot or host change, pass a new confirmed calibration
through `--refresh-calibration` while keeping the original `--calibration`.

```sh
uv run --locked --project platform wb tune --all \
  --bundle "$dataset_bundle" --seed 72 \
  --calibration "$calibration_directory/calibration.json" --k6-tools "$k6_tools" \
  --output "$roster_directory"
```

For a single sweep, the output directory holds its ledger directly.

```sh
uv run --locked --project platform wb tune "$entry_manifest" \
  --allocation "$allocation" --bundle "$dataset_bundle" --seed 72 \
  --calibration "$calibration_directory/calibration.json" --k6-tools "$k6_tools" \
  --output "$sweep_directory"
uv run --locked --project platform wb freeze "$entry_manifest" \
  --allocation "$allocation" --sweep "$sweep_directory"
```

Each configuration uses the campaign search budget and classifier. The sweep
restores before every attempt and uses the legal stock ceiling for
five-minute holds across both tuning seeds. Each stage starts new searches at
the carried configuration's highest passing rate. The opening rate is 50
arrivals/s when no carried result is available, with recorded pilot rates used
for the corresponding Enterprise revision 2 baseline configurations. The
sweep records each starting rate in tenths of an arrival per second.
Stage and shortlist selection starts with the highest passing search rate.
Final selection starts with the highest confirmed rate. Differences under
5% tie. A lower-rate candidate can also enter a common-rate comparison if
that candidate hit an external limit above its own passing rate and at or
below the highest demonstrated rate, with no entry-attributed failure in
that interval. Use probes for this decision during screening and repeated
holds during confirmation. Unresolved attribution can count when the attempt
records external signals. At a common rate, compare CPU microseconds per
correct completion, then phase peak memory, then the baseline and
registration order. Resource differences
under 5% tie. Use a metric only when all remaining contenders have it.
For stage and shortlist ties, the sweep first uses the highest rate with
valid passing screening probes from every contender. If one contender
skipped the lowest eligible passing rate and the others passed it, the sweep
tries a single extra probe at that rate. The sweep records the attempt IDs
used for a probe-based comparison.

When a comparison needs three-minute holds, it starts at the lowest eligible
demonstrated rate and halves after a failed gate, for up to three rates. If
none passes for all contenders, the sweep stops without a selection. The
planning output lists the stage and shortlist allowance for these holds
separately.

Screening probes hold for 30 seconds. Tuning holds last three minutes, with a
20-second warm-up for probes and tie comparisons and a 60-second warm-up for
confirmation. Up to two finalists run two holds per candidate rate using the
same two seeds. Both holds must pass to confirm that rate. A final comparison
reuses confirmation holds when both finalists have them at the common rate.
Otherwise both finalists run two fresh comparison holds. Campaign attempts
use their own search and five-block confirmation protocol.

Repeat the same tune command to resume. If the host reboots, keep the
original calibration argument and add `--refresh-calibration` with a new
confirmed receipt covering the original ceiling. Keep `sweep.json`, the
SQLite ledger, session calibrations, plans and attempt evidence together.
The sweep summary names each configuration, the staged selections,
finalists, confirmed rates, disclosed limits and attempt IDs with evidence
checksums. Each common-rate comparison records why its contenders qualified,
including the blocked rate and external signals when applicable. Interrupted
and replaced attempts remain in the ledger.

Commit the generated
`tuning/<implementation>/<entry>/<profile>/<allocation>.json` receipt
before qualification. Keep its exact build receipt and OCI archives.
`wb freeze --sweep` verifies the retained sweep and checksums, then seals the
effective values and digests of the registration, deployed inputs and
verified runtime settings. It uses canonical sorted compact JSON for the
sweep and configuration digests. Repeating the freeze with identical
inputs preserves the original receipt. To begin a review of a changed
deployment, retain the previous receipt in Git and archive its sweep.
Register and run a fresh sweep in the new revision without the previous
receipt for the affected allocation. Runtime resolution rejects a retained
receipt whose inputs have changed.

For an untuned campaign, build the entry and freeze its registered baseline:

```sh
uv run --locked --project platform wb freeze "$entry_manifest" --allocation baseline --baseline
```

This seals the registered baseline values, fixed settings and deployed inputs.
Qualification verifies and records the live inputs, and the campaign binds to
that qualifying record. Result publications label these configurations
**baseline (untuned)**.

## Qualification

Run `wb compliance` against a freshly started Small attempt with the
frozen configuration on the benchmark host. See the [compliance guide](../compliance/README.md) for the retained
evidence, official dataset selection and infrastructure retry.

## Dataset scales

```sh
uv run --locked --project platform wb dataset generate --scale growth --revision 2 --output /path/to/new/growth-v2
uv run --locked --project platform wb prepare implementations/IMPLEMENTATION/entries/ENTRY/entry.yaml --scale growth
uv run --locked --project platform wb reset implementations/IMPLEMENTATION/entries/ENTRY/entry.yaml --scale growth
uv run --locked --project platform wb start implementations/IMPLEMENTATION/entries/ENTRY/entry.yaml --scale growth
uv run --locked --project platform wb dataset verify
```

Use `small`, `growth`, or `enterprise` for `--scale` on generation, preparation, reset and startup. Dataset revision 2 is the default for compliance and benchmarking. Pass `--revision 1` to reproduce a published revision 1. The runtime keeps one canonical archive set per scale, revision and pinned inputs under `WB_STATE_DIR/snapshots`. Entries with matching preparation inputs share a bookkeeping delta across allocations. Start and reset with the same selection used to prepare the snapshot. Run `wb prepare` once to populate the shared cache when upgrading an existing state directory. Benchmark plans inherit the revision from the supplied bundle and pin its manifest digest.

Generation writes UTF-8 `COPY` files ordered by primary key, an `objects/` directory keyed by S3 object key, and `manifest.json` with the row hashes, next identity values, object lengths and SHA-256 hashes, and public fixture logins. Run generation into two new directories to compare their manifests. Both revisions fix the business clock at `2026-01-01T12:00:00Z` and start with no reports or issued tokens. Authentication continues to use the current time.

Run verification against an idle runtime started from the prepared snapshot, before issuing sessions. To verify a standalone load, pass `--container NAME --database DB --user ROLE --manifest PATH` and set `WB_S3_ENDPOINT`, `WB_S3_REGION`, `WB_S3_BUCKET`, `WB_S3_ACCESS_KEY_ID` and `WB_S3_SECRET_ACCESS_KEY` for its private bucket.

Preparation either verifies the supplied portable bundle or compares two independently generated manifests before loading. It keeps the verified `dataset-manifest.json` beside the offline archives. The snapshot receipt records the logical manifest digest, database footprint, shared buffers and physical snapshot ID. `wb reset` checks the archives and restores them to fresh, durable volumes. `wb start` applies the delta, then verifies representative rows and objects, database and schema identities, sequences, counters, queue baseline and readiness. Each attempt's `restore.json` records archive sizes, free space and restore-to-ready timings. Time spent waiting between `wb reset` and `wb start` is excluded. See the [dataset revision records](../datasets/README.md) for measured footprints and restore times.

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

## Capacity workload

Build the instrumented Linux amd64 k6 and its calibration fixture from the
[workload toolchain lock](k6/lock.toml). The build uses the pinned source,
vendored dependencies and a digest-pinned Go image. It checks both binaries
against the lock. Stock k6 2.4.0 exposes an aggregate drop count. Its
JavaScript iteration index advances for dispatched iterations, so replay
would select the wrong plan slots after a drop.

```sh
python3 platform/scripts/build-workload-k6.py /path/to/new/wb-k6
```

Run a short diagnostic or confirm the generator ceiling before freezing a
campaign. The default confirmation tests two five-minute holds at each
candidate, trying lower candidates within a tier if delivery fails. It
checks the host before each hold and checks effective generator CPU and
memory settings from inside the cgroup. The fast loopback fixture runs on
`0–5,12–17` and exercises the same replay code, upload bands, binary checks
and observation spool as the capacity workload. Its JSON sizes and delay
patterns are synthetic. Provisional calibration records a highest tested
clean rate and leaves the ceiling unset.

```sh
wb benchmark calibrate --k6-tools /path/to/wb-k6 --output /path/to/new/provisional \
  --rate 100 --rate 250 --rate 750 --seconds 4 --repeat 1
wb benchmark calibrate --k6-tools /path/to/wb-k6 --output /path/to/new/confirmed --confirm
```

Stock reporting shows the requirements of both the five-minute hold and
the overload attempt, with warm-up. It compares demand with the eligible
records in each supplied bundle by organisation size, action and role.
Available counts are per guard. Guards can share the same starting stock,
so only a successful allocation proves that the complete attempt fits.
Repeat `--bundle` as scales become available. A scale with no supplied bundle
has demand and a null supply.

```sh
wb benchmark stock --bundle /path/to/small-v2 --seed 72 \
  --rate 1000 --rate 5000 --rate 10000 --output /path/to/new-stock.json
wb benchmark plan --bundle /path/to/dataset --seed 72 --rate 1000 \
  --ceiling 1000 --output /path/to/new/slot-plan
```

Choose `--overload` for the overload schedule. The plan reserves independent
work orders for version-changing commands, including task commands. It
reserves conflict pairs before ordinary writes, reserves cumulative project
headroom and keeps seeded schedules occupied even if a write would free one.
The successful plan contains a stock allocation by organisation, membership
and guard. Revision 2 seeds ready-to-complete work orders, budget conflict
pairs and unread assignment notifications for current Viewers. Planning fails
with the first unavailable reservation and leaves the output path unused.

For each block, mint one private file covering the users of all its plans.
Install its digest rows into each restored database before the timed phases.
Mint a fresh block file when the original can no longer cover the attempt.
The sealed plan identifies a sign-in by its public fixture user ID. Replay
derives the fixture credentials and sends the ordinary `POST /session`.
Other arrivals use their block bearer.

```sh
wb benchmark mint-tokens --plan /path/to/slot-plan --block-tokens /path/to/private/block.json
wb benchmark install-tokens --block-tokens /path/to/private/block.json \
  --container NAME --database wb --user wb_admin
wb benchmark replay --plan /path/to/slot-plan --block-tokens /path/to/private/block.json \
  --k6-tools /path/to/wb-k6 --output /path/to/new/attempt
wb benchmark reconcile --plan /path/to/slot-plan --attempt /path/to/attempt \
  --dataset-manifest /path/to/dataset/manifest.json --container NAME --database wb --user wb_admin \
  --output /path/to/new/reconciliation.json
```

Run reconciliation after drain and before tearing down the services. Set the
five `WB_S3_*` settings from dataset verification for object reconciliation.
The collector checks committed records, version advances, activity records,
planned conflicts, notification events and report and attachment objects.
It uses committed state and includes warm-up. The campaign executor owns
continuous queue sampling, deletion observation times and attempt scoring.

### Workload artifacts

- `plan.json` seals the versioned JSON Lines phase files, upload assets and
  stock allocation by SHA-256. The workload seed, dataset manifest digest,
  contract pin and realised operation, organisation and actor counts are
  recorded. A plan slot key is the plan digest, phase ID and zero-based ordinal.
- `attempt.json` binds observations to that plan, the toolchain and replay
  script. It includes the phase UTC anchors, effective limits, delivery
  counts, 30-second dispatch and send p99 windows, CPU windows and maximum
  in-flight requests. The binary spool retains individual observations for
  conversion to the result records in #75.
- Each `PHASE.wbslots` has a 64-byte little-endian header with magic
  `WBSLOTS1`, planned count, executor rate and time unit in nanoseconds,
  Unix UTC anchor in nanoseconds, elapsed and process CPU nanoseconds and
  maximum in-flight HTTP requests. Each subsequent 64-byte row has the
  implicit slot ordinal and due offset `floor(ordinal × timeUnit / rate)`.
  The [reader](src/wb/benchmark/observations.py) defines the field order.
  Dispatch, HTTP send, full response and iteration-complete offsets use
  monotonic nanoseconds from the anchor. The terminal code distinguishes
  unobserved slots, VU exhaustion, executor deadline drops and dispatches.
  Dispatched slots can lack a response or final iteration timestamp after
  interruption. HTTP status, k6 error code, checked problem, body lengths
  and safe returned record ID/version accompany completed observations.
  Keep the local logs, host process sample and block credential file private.

## Campaigns

Stage the pinned k6 and fixture tools and build each entry. Retain the qualifying
Small pass for each reviewed configuration and provide the portable bundle for
the selected official dataset revision. Confirm generator calibration on the
benchmark host. Use a new private campaign directory on the benchmark ext4
filesystem that holds Docker and `WB_STATE_DIR`.

```sh
uv run --locked --project platform wb campaign plan \
  --entry implementations/ENTRY/entries/RUNTIME/entry.yaml \
  --bundle "$dataset_bundle" --seed 72 --output "$campaign_directory" \
  --calibration "$calibration_directory/calibration.json" --pilot-lowest 250
uv run --locked --project platform wb campaign run \
  --resume "$campaign_directory" --k6-tools "$k6_tools"
```

Repeat `--entry` for the roster. All three allocations are included by default.
The [first official campaign](https://github.com/TLB-Labs/web-benchmark/issues/81)
uses `--allocation baseline` (6 cores, 4 GiB) with the untuned baseline for
each entry. Repeat `--allocation` to select other allocations in future
campaigns. The `wb benchmark` spelling is also
supported. Pass the pilot's lowest qualifying
baseline sustainable throughput in arrivals/s. Omitting it records the high
reference condition as unavailable. Keep the same committed checkout and private
`WB_STATE_DIR` on resume. After a reboot or host setting change, reconfirm
calibration and pass the new receipt with `run --calibration`. The refreshed
ceiling must cover the sealed campaign ceiling.

The plan reports and records the projected peak for the search session, each
confirmation and reference block, and each overload block. Planning fails if a
session exceeds the free space at the campaign destination. Each projection
counts its live snapshot archives, accumulated workload plans and capture, and
a reserve for one live restore plus space for WAL, Redis growth and in-progress
evidence. Evidence estimates use the calibration ceiling, room for replacements,
the pilot's archive sizes and spool observations, and measured plan compression.
With 12 entries, three allocations, Enterprise revision 2 and a 500 arrivals/s
ceiling, the projection peaks at 95.5 GB without an additional high reference
hold and 97.3 GB with the example's 200 arrivals/s high reference hold. Actual
free space is checked on resume, as the executor moves between sessions and
before preparing or restoring volumes.

The executor prepares snapshots outside the attempt timer, as each session first
needs them. It loads one canonical PostgreSQL and RustFS snapshot from the
official bundle. Entry preparation restores those volumes, installs the entry's
bookkeeping, compares the schema, verifies every canonical row and object, and
checks that the queue is empty before archiving. It shares the canonical RustFS
and PostgreSQL archives across entries. Each entry retains a checksummed recipe
for the verified bookkeeping command and PostgreSQL role limit, plus an empty
Redis archive when the entry uses Redis. Planning caps the recipe at 64 KiB.
Preparation caps the Redis archive at 8 MiB and the entry cache at 32 MiB,
including the manifest and receipt. The same delta can serve allocations
with identical preparation inputs. An attempt verifies the archive and delta
checksums, restores fresh volumes, applies the bookkeeping recipe, and runs
the restore and empty-queue checks before warm-up. The cache keeps each delta
through its last planned session and evicts it at the next session or at
campaign completion. Snapshot receipts survive eviction. The retained Small
pass supplies the qualification evidence for the campaign.

One untimed Enterprise v2 Go baseline restore with the desktop active took
34.94 s to readiness, including 0.385 s to apply its 172-byte delta. The
pilot's median restore-to-ready time was 30.056 s.

The machine-wide campaign lock serializes campaigns and tuning sweeps across
state directories. The runtime transition lock covers individual start and teardown
operations. The running entry owns the fixed ports while measurement and drain
proceed. Use a separate runtime state directory for unrelated work. On resume,
the executor cleans up resources belonging to its precommitted attempt IDs or
its interrupted snapshot preparation. It reuses completed cache entries and
resumes the sealed schedule at the next eligible attempt.

`campaign.sqlite3` stores the roster, block seeds, planned order, rates in
integer tenths of arrivals/s, schedule, original and replacement attempt IDs,
and checksums of finalized evidence. Once written, the confirmation and
overload schedules are reused on resume. Each attempt retains versioned JSON
evidence, cgroup and service samples, queue observations, and the runner's
native slot traces. The attempt links to the shared sealed slot plan and to its
session calibration and environment evidence. Shared plans and private campaign
runtime logs are gzip-compressed on disk. The runner stages the original plan
bytes before it starts k6. Private bearer files and runtime logs stay local.
Memory eligibility records whether the cgroup readings
established the peak within the measured phase boundaries.

Keep the ledger, snapshot and attempt receipts, and checksum indexes. Keep raw
traces, shared plans, telemetry and other report inputs until publication and
verification have bound their evidence. After verifying the publication and
closing any investigation, prune local raw spools, private logs, bearer files
and disposable runtime state. Keep any inputs needed to rebuild or replay the
published edition as described in the [publication runbook](results.md).

The platform pytest job includes the synthetic campaign tests and exercises
search, classification, queue gates, and interruption and resume.

## Result publications

Use [the result publication runbook](results.md) to convert retained campaign
evidence, publish it, verify an edition, or replay an attempt from its pinned
checkout. The platform job exercises the four commands on synthetic evidence.
