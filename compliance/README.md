# Compliance

The shared pytest suite exercises the running entry through nginx at
`127.0.0.1:18080`. It uses the pinned Python and pytest in the platform
toolchain and uv lock. Start a fresh attempt from a verified Small snapshot for
each run. Cases that write to the database use independent disposable fixtures.

## Run the Laravel tracer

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
   A complete tracer run covers every nonempty coverage-map category for its
   seven operations and checks the canonical schema before and after the run.

The JSON evidence records version and digest inputs, stable case IDs, HTTP
statuses and timings, safe PostgreSQL witness outcomes and pytest outcomes.
Keep fixtures, credentials, raw bodies, PostgreSQL rows and server logs out of
the evidence file. This tracer establishes the harness for further areas and
covers the registration and organisation access slice.
