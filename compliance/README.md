# Compliance

The shared pytest suite exercises the running entry through nginx at
`127.0.0.1:18080`. It uses the pinned Python and pytest in the platform
toolchain and uv lock. Start a fresh attempt from a verified Small revision 2
snapshot for each run. Cases that write to the database use independent
disposable fixtures.

The suite requires at most two concurrent HTTP request slots in the web tier
per running entry. Count any request already held open by a transaction gate
toward that limit when adding cases.

## Run the Laravel PHP-FPM entry

From the checkout root with the [pinned platform toolchain](../platform/README.md):

```sh
wb_entry=implementations/laravel/entries/php-fpm/entry.yaml
uv run --locked --project platform python implementations/laravel/entries/php-fpm/stage.py
uv run --locked --project platform wb build "$wb_entry"
uv run --locked --project platform wb prepare "$wb_entry"
uv run --locked --project platform wb start "$wb_entry"
uv run --locked --project platform wb compliance
uv run --locked --project platform wb stop
```

The benchmark host needs the pinned supporting images and slice policy described
in the platform guide. Each entry uses its own manifest and build staging.
Start the entry on the idle benchmark host for the selected allocation, from a
clean committed checkout. Use `WB_STATE_DIR` or `wb compliance --state-dir`
to select the running attempt's private state directory. Start from a fresh
restore each time you execute any part of the suite.

## Qualification evidence

`wb compliance` prints the verdict and evidence path. A qualifying verdict
requires every case to pass, all 50 operations to have all required coverage,
and schema checks before and after the suite. Start the active allocation
from a committed `wb freeze` receipt and its retained images. The command
verifies the frozen configuration against the live processes, services and
allocation and records the reviewed input digest for comparison with review
evidence. For diagnostics, run the pytest suite directly.

The per-user qualification ledger lives at
`~/.local/state/web-benchmark-compliance/v1/<configuration-sha256>/`. Keep the
ledger across checkouts and runtime state directories. Each execution has an
`attempts/<attempt-id>/qualification.json` verdict with the resolved inputs,
checkout commit, physical Small snapshot and observed placement, and a
`suite.json` with redacted cases and witnesses. The verdict records the SHA-256
of the suite evidence. A diagnostic execution keeps its redacted report in the
runtime attempt directory. Keep both directories when archiving evidence.

Changing a pin, executable, effective setting, service, schema, contract,
suite or Small manifest changes the configuration digest and requires a new
full pass. Review status and physical restore IDs are recorded separately from
that digest. A confirmed defect invalidates a retained pass with
`wb compliance --invalidate CONFIGURATION_SHA256 --incident ISSUE_URL`.

The selected official dataset defaults to the published Enterprise revision
matching the platform's default revision. Use `--official-scale growth` if
the pilot selects Growth, and `--official-revision N` to select a revision.
An official-scale-only change writes a selection receipt in `selections/`
that references the original Small pass and its checksums. The selected
official revision needs fresh snapshot verification and pilot evidence before
official scoring.

After a documented infrastructure failure, record the failure and correction
in a GitHub issue, stop the runtime, start from a fresh restore and run
`wb compliance --retry ATTEMPT_ID --incident ISSUE_URL`. The ledger keeps both
executions and allows one retry for that configuration. A case failure,
missing witness, coverage gap or schema failure leaves the configuration
non-qualifying.

GitHub-hosted CI uses `--ci-no-slice` on prepare and start. Hosted runners lack
the benchmark CPU topology. In CI, the lifecycle skips the application slice
and the supporting services' fixed CPU affinity. It builds images from source
and copies any frozen baseline values into the entry manifest in its disposable
checkout. It keeps the Docker memory settings for supporting services, Small
restore, readiness, ingress and shutdown. The runtime and compliance receipts
mark CI placement, which is ineligible for qualification. For each selected
entry, hosted smoke runs three pytest shards in parallel. Each shard uses the
source build and starts a fresh Small restore with its own services and
workers. The three shards cover the complete collection with
each case assigned once. Each shard checks coverage on the full collection before
selecting its cases and checks the schema around its own execution. The two
attempt-exhaustion cases run last in their respective shards so a failed recovery
cannot leave queued work for later cases.

The Laravel PHP-FPM smoke also runs five existing cases on a fresh restore
with a test-only fault injector. The smoke proves that the cases pass
on the unchanged entry. The second execution checks that each injected
fault reaches and fails its intended assertion. Four faults change responses
after nginx and before contract validation. The duplicated job effect commits
an extra notification batch before the case counts its durable effects.

## Extend the suite

1. Add a `wb_case` mark with a stable case ID and the relevant
   `(operationId, category)` pairs from the [coverage map](../contract/coverage.yaml).
   Give parameterised cases explicit stable IDs.
2. Send business requests with `api.operation`. The harness validates the status,
   response media, required headers, empty bodies and schema using the offline
   OpenAPI registry and format checkers. Assert the operation's semantics in
   the case using `require` with static diagnostics.
3. Use `observer` for committed PostgreSQL state. It uses fresh read-only
   transactions. Use `control` for narrowly scoped disposable fixture writes.
   Compare effects in test memory and record only safe counts and outcomes in
   the evidence witnesses.
4. Cover every nonempty category in the coverage map. A complete run checks
   the canonical schema before and after the suite.
5. Give `isolation_cases` the operation IDs and supply normal invocations,
   actors and alternate references to `check_isolation`. OpenAPI supplies
   path targets and available permission denials. The coverage map enables
   bearer, organisation membership, foreign body and invisible record cases.
6. Use `witnessed_race` with one callable per independent client and a
   PostgreSQL transaction gate. The release barrier starts the requests
   together. Release the database gate after observing each request waiting
   at the boundary. Missing observations are recorded as inconclusive and
   prevent the suite from passing.

The JSON evidence records version and digest inputs, stable case IDs, HTTP
statuses and timings, safe PostgreSQL witness outcomes, and pytest outcomes and
durations by phase. Hosted smoke evidence also identifies the shard.
Keep fixtures, credentials, raw bodies, application data rows and server
logs out of the evidence file.

The organisation switching case alternates authenticated reads of two
organisations with distinct settings and checks both membership and bearer
denials. For FrankenPHP entries it reads the native thread counters
from the web container's private Caddy admin socket, which a FrankenPHP entry serves at `/app/var/run/caddy-admin.sock`. Each serial read must
advance one worker's counter. The evidence records the worker threads shared
by the two organisations and checks that the worker restarts and crashes
counters did not change during the case.

## Build-phase scope

While an entry is still being built, `--wb-scope FILE` lists the operation IDs it implements (one per line, `#` comments allowed). Cases that claim any operation outside the scope are skipped and recorded as `outOfScope` in the evidence, and required coverage is limited to the scope. The CI smoke passes `implementations/<implementation>/entries/<entry>/compliance-scope.txt` when it exists. Delete that file when the entry implements every operation. Qualifying runs never use a scope, and the evidence records the scope that was used.

## Job and worker fault cases

Hosted CI smoke and a full qualifying run include `wb_queue_fault`. Select
these long cases on a fresh disposable attempt with this command.

```sh
uv run --locked --project platform pytest compliance -q -m wb_queue_fault \
  --wb-diagnostic --wb-evidence "$WB_STATE_DIR/queue-faults.json"
```

Use `-m 'not wb_queue_fault'` with `--wb-diagnostic` for a shorter
diagnostic run. Diagnostic evidence omits the full-suite coverage gate.

The cases create real jobs through nginx with independent organisations.
A scoped PostgreSQL trigger blocks at a canonical notification write or at a
command's pre-commit boundary. The trigger and transaction gate are removed
after their case. Queue inspection and a separate PostgreSQL session witness
reservations, blocked handlers, the rollback and durable effects. Worker
replacement retains supporting service state. A successful PostgreSQL COMMIT
or S3 write or delete response can be held on the worker connection to kill the
worker after the dependency effect. For PostgreSQL queues with atomic acknowledgement, queue
inspection observes the reservation disappear with the committed effect.
Separate acknowledgements require a witnessed replay after replacement.

The shutdown case queues a sentinel after SIGTERM. A dependency gate would
expose any new execution while the worker group exits. The 30-second platform
deadline permits up to two seconds for Docker command and observation
overhead. The healthy notification is held for roughly 118 seconds and a
separate timed attempt must leave no effect before its retry. The report cases hold a successful write while checking that the object is
unpublished, release a healthy attempt near 120 seconds, and prove that a
timed-out or killed attempt cannot publish its key. A separate report runs
through three killed starts and settles one durable failure and notification.
The Viewer journey checks the 30-second deadline on the designated report for
the first Small organisation over calendar year 2025.

Witnesses contain monotonic event times, fixture record IDs, queue count
deltas, checksums, expected limits and redacted lifecycle events. The evidence
inputs identify the worker processes, queue, resource settings, images and
source record. Raw SQL, wire traffic, entry logs and credentials stay out of
the evidence. At the Horizon 135-second reservation setting, each case that
exhausts three hard-killed starts needs about seven minutes. The smoke runs
these two cases on separate runners, keeping the real lease and timeout
intervals used in qualification.
