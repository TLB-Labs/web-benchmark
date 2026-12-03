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
