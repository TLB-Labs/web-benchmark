# Compliance

The shared pytest suite exercises the running entry through nginx at
`127.0.0.1:18080`. It uses the pinned Python and pytest in the platform
toolchain and uv lock. Start a fresh attempt from a verified Small revision 2
snapshot for each run. Cases that write to the database use independent
disposable fixtures.

## Run the Laravel PHP-FPM entry

From the checkout root with the [pinned platform toolchain](../platform/README.md):

```sh
wb_entry=implementations/laravel/entries/php-fpm/entry.yaml
uv run --locked --project platform python implementations/laravel/entries/php-fpm/stage.py
uv run --locked --project platform wb build "$wb_entry"
uv run --locked --project platform wb prepare "$wb_entry"
uv run --locked --project platform wb start "$wb_entry"
uv run --locked --project platform pytest compliance -q --wb-evidence /tmp/wb-compliance.json
uv run --locked --project platform wb stop
```

The benchmark host needs the pinned supporting images and slice policy described
in the platform guide. Each entry uses its own manifest and build staging.
The pytest command is shared across entries. Use `WB_STATE_DIR` or
`--wb-state-dir` to select the running attempt's private state directory.

GitHub-hosted CI uses `--ci-no-slice` on prepare and start. Hosted runners lack
the benchmark CPU topology. In CI, the lifecycle skips the application slice
and the supporting services' fixed CPU affinity. It keeps the production images,
configuration, Docker memory settings for supporting services, Small restore,
readiness, ingress and shutdown. The runtime and compliance receipts mark this
placement. Official runs require the benchmark host placement.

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
4. Extend the set of required operations in `conftest.py` when their cases land.
   A complete run covers every nonempty category required for the implemented
   operations and checks the canonical schema before and after the suite.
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
statuses and timings, safe PostgreSQL witness outcomes and pytest outcomes.
Keep fixtures, credentials, raw bodies, application data rows and server
logs out of the evidence file.

## Build-phase scope

While an entry is still being built, `--wb-scope FILE` lists the operation IDs it implements (one per line, `#` comments allowed). Cases that claim any operation outside the scope are skipped and recorded as `outOfScope` in the evidence, and required coverage is limited to the scope. The CI smoke passes `implementations/<implementation>/entries/<entry>/compliance-scope.txt` when it exists. Delete that file when the entry implements every operation. Qualifying runs never use a scope, and the evidence records the scope that was used.
