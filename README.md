<img src="assets/icon.svg" width="64" height="64" alt="">

# Web Benchmark

Web Benchmark compares programming languages, frameworks and runtimes by implementing the same field-service application in each stack. It measures sustainable throughput and compares latency and resource use at common arrival rates to help developers decide whether switching stacks would justify the work. The first release will use those measurements to estimate application compute costs.

The application is an HTTP API for organisations that manage customers, projects, work orders and tasks. The capacity workload mixes authenticated reads, transactional writes, attachment transfers and operations that trigger background jobs such as notifications and CSV reports. The API also enforces membership permissions, project budgets and task scheduling rules. See the [first-release spec](https://github.com/TLB-Labs/web-benchmark/issues/31) for the design and its amendments.

## Release roster

The first release specifies 10 implementations and 12 entries. An implementation is one codebase. An entry pins its framework and serving runtime, so Laravel and Symfony each have two entries that share application code. The channel describes the framework release.

| Entry | Framework pin | Runtime pins | Channel |
| --- | --- | --- | --- |
| [`laravel/php-fpm`](implementations/laravel/entries/php-fpm/entry.yaml) | Laravel 13.45.0 | PHP-FPM 8.5.13 | stable |
| [`laravel/octane-frankenphp`](https://github.com/TLB-Labs/web-benchmark/issues/45) (pending) | Laravel 13.45.0 | PHP 8.5.13, Octane 2.26.0, FrankenPHP 1.14.0 | stable |
| [`symfony/php-fpm`](implementations/symfony/entries/php-fpm/entry.yaml) | Symfony 8.2.0 | PHP-FPM 8.5.13 | stable |
| [`symfony/frankenphp-worker`](implementations/symfony/entries/frankenphp-worker/entry.yaml) | Symfony 8.2.0 | PHP 8.5.13, FrankenPHP 1.14.0 in worker mode | stable |
| [`laravel-rust/tokio`](implementations/laravel-rust/entries/tokio/entry.yaml) | Laravel Rust 0.1.4 | Tokio 1.54.1, built with Rust 1.100.1 | beta |
| [`axum/tokio`](implementations/axum/entries/tokio/entry.yaml) | Axum 0.8.9 | Tokio 1.54.1, built with Rust 1.100.1 | stable |
| [`loco/tokio`](implementations/loco/entries/tokio/entry.yaml) | Loco 1.4.0 | Tokio 1.54.1, built with Rust 1.100.1 | stable |
| [`go/net-http`](implementations/go/entries/net-http/entry.yaml) | Go `net/http` 1.27.4 | Go 1.27.4 | stable |
| [`gin/net-http`](implementations/gin/entries/net-http/entry.yaml) | Gin 1.12.0 | Go 1.27.4 | stable |
| [`django/gunicorn`](implementations/django/entries/gunicorn/entry.yaml) | Django 6.1.3 | Python 3.14.10, Gunicorn 27.0.1 | stable |
| [`fastapi/uvicorn`](implementations/fastapi/entries/uvicorn/entry.yaml) | FastAPI 0.165.0 | Python 3.14.10, Uvicorn 0.55.0 | stable |
| [`laravel-go/net-http`](implementations/laravel-go/entries/net-http/entry.yaml) | Laravel Go v0.1.1 | Go 1.27.4 | beta |

## How entries are compared

- **Shared inputs.** Every entry implements the same OpenAPI contract and behavioural rules, uses the canonical PostgreSQL schema, and serves through the same pinned nginx. Official runs restore the same verified dataset revision and use matching seeded arrival schedules and resource allocations on one documented benchmark machine. The protocol records when the generator or supporting services limit a measurement.
- **Equal tuning.** Idiomatic production uses each stack's documented production practices. Every entry gets the same tuning budget at each resource allocation. The selected settings and exact inputs become its frozen configuration.
- **Compliance before measurement.** An entry is qualifying for an official run only after its exact frozen configuration passes every required case of the shared compliance suite on Small, through nginx. The suite checks business behaviour, organisation isolation, concurrency, files and worker recovery.
- **Source records and review.** Source records cite production choices, departures from defaults and known limitations. A human reviews the PHP entries. An independent agent reviews the Rust, Go and Python entries against cited primary sources. Review covers the exact source, deployment, tuning and evidence.

## Repository map

| Path | What it contains |
| --- | --- |
| [`contract/`](contract/) | Shared OpenAPI contract, behavioural rules and compliance coverage map |
| [`schema/`](schema/) | Canonical PostgreSQL migrations, grants and index overlay |
| [`platform/`](platform/) | Pinned toolchain, `wb` CLI, entry manifest schema, runtime lifecycle, dataset generator and workload tools |
| [`compliance/`](compliance/) | Shared pytest suite and its evidence harness |
| [`implementations/`](implementations/) | Application code, entry manifests, build inputs and source records |
| [`workload/`](workload/) | Capacity workload and slot planner overview. The tooling lives in [`platform/src/wb/benchmark/`](platform/src/wb/benchmark/). |
| [`datasets/`](datasets/) | Dataset revision manifests and generation and restore evidence for Small, Growth and Enterprise |
| [`results/`](results/) | Planned home for result records, price tables, result publication manifests and corrections |
| [`site/`](site/) | Planned home for the static results site |

## Quickstart

From the checkout root on Linux amd64 with system Python 3.12 or newer, bootstrap the pinned toolchain and validate the manifests and contract.

```sh
wb_tools="$(mktemp -d)/tools"
python3 platform/scripts/bootstrap.py "$wb_tools"
export PATH="$wb_tools/bin:$PATH"
export UV_PYTHON="$wb_tools/python/bin/python3.14"
export UV_PYTHON_DOWNLOADS=never
export PYTHONTZPATH=""
uv run --locked --project platform wb manifest validate
uv run --locked --project platform wb contract validate
```

Use a private state directory. The runtime shares fixed ports across checkouts, so wait for any active attempt to finish before preparing or starting your entry. Host setup covers Docker, the systemd slice policy and provisioning the pinned supporting images. See the [platform guide](platform/README.md#runtime).

```sh
mkdir -p "$HOME/.cache"
export WB_STATE_DIR="$(mktemp -d "$HOME/.cache/wb-quickstart.XXXXXX")"
wb_entry=implementations/laravel/entries/php-fpm/entry.yaml
uv run --locked --project platform python implementations/laravel/entries/php-fpm/stage.py
uv run --locked --project platform wb build "$wb_entry"
uv run --locked --project platform wb prepare "$wb_entry" --allocation baseline --scale small --revision 2
uv run --locked --project platform wb start "$wb_entry" --allocation baseline --scale small --revision 2
```

Run a diagnostic registration case and keep its evidence in the same state directory. Run `wb stop` after the test even if it fails. The [compliance guide](compliance/README.md) covers the full suite and evidence requirements for qualifying.

```sh
uv run --locked --project platform pytest compliance -q --wb-diagnostic -k test_founder_registration --wb-evidence "$WB_STATE_DIR/compliance.json"
uv run --locked --project platform wb stop
```

## Release status

The contract, canonical schema, runtime lifecycle, dataset revisions, shared compliance suite and capacity workload tooling are in place. The entry builds are nearly complete. [Laravel Octane on FrankenPHP (#45)](https://github.com/TLB-Labs/web-benchmark/issues/45) and [FastAPI collaboration, jobs and reports (#69)](https://github.com/TLB-Labs/web-benchmark/issues/69) are still in progress.

Still to come:

- [Equal tuning and freeze (#73)](https://github.com/TLB-Labs/web-benchmark/issues/73) and the [compliance gate (#71)](https://github.com/TLB-Labs/web-benchmark/issues/71)
- [Campaign executor (#74)](https://github.com/TLB-Labs/web-benchmark/issues/74), [result records, verification and replay (#75)](https://github.com/TLB-Labs/web-benchmark/issues/75), [application compute estimates and context metrics (#76)](https://github.com/TLB-Labs/web-benchmark/issues/76), and the [static results site (#77)](https://github.com/TLB-Labs/web-benchmark/issues/77)
- [Benchmark-host pilot (#78)](https://github.com/TLB-Labs/web-benchmark/issues/78), [independent agent review (#79)](https://github.com/TLB-Labs/web-benchmark/issues/79) and [human review of the PHP entries (#80)](https://github.com/TLB-Labs/web-benchmark/issues/80)
- [First official campaign and result publication (#81)](https://github.com/TLB-Labs/web-benchmark/issues/81) and the [fork guide (#82)](https://github.com/TLB-Labs/web-benchmark/issues/82)

## Licence and contributions

TLB Studio Ltd licenses this repository's own code, docs and data under the MIT licence. Each framework and dependency keeps its own licence. See [LICENSE](LICENSE).

There is no `CONTRIBUTING` file. The [glossary](GLOSSARY.md) defines shared terms, and [GitHub Issues](https://github.com/TLB-Labs/web-benchmark/issues) tracks work and evidence-backed challenges.
