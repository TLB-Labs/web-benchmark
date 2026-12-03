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
