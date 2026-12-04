import argparse

from wb import compliance, contract, manifest, schema
from wb.benchmark import cli as benchmark
from wb.dataset import cli as dataset
from wb.deployment import cli as deployment
from wb.results import cli as results
from wb.runtime import lifecycle
from wb.tuning import cli as tuning


def main() -> int:
    parser = argparse.ArgumentParser(prog="wb", description="Web Benchmark platform tooling")
    commands = parser.add_subparsers(dest="command", required=True)
    contract.add_commands(commands)
    manifest.add_commands(commands)
    schema.add_commands(commands)
    dataset.add_commands(commands)
    benchmark.add_commands(commands)
    lifecycle.add_commands(commands)
    compliance.add_commands(commands)
    results.add_commands(commands)
    deployment.add_commands(commands)
    tuning.add_commands(commands)
    args = parser.parse_args()
    return args.run(args)
