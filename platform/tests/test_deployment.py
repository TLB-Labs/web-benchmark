from fractions import Fraction
import json
from pathlib import Path

import pytest

from wb.campaign.protocol import high_reference_rate
from wb.deployment.dependencies import cargo_packages, composer, go_packages, python_packages
from wb.deployment.evidence import duration_summary
from wb.results.analysis import validate_prices
from wb.results.compute import GIB, compute, price_plan, ratio, size, sizing_evidence
from wb.results.format import validate

ROOT = Path(__file__).resolve().parents[2]


def test_price_snapshot_worked_examples_and_exact_boundaries():
    prices = json.loads((ROOT / "platform/prices/2026-12-03.json").read_text())
    validate_prices(validate("prices", prices))

    holds = [{"attemptId": str(i), "busyCPUs": ratio(cpu), "peakBytes": 4 * GIB}
             for i, cpu in enumerate((Fraction(7, 5), Fraction(4, 5), Fraction(3, 2)))]
    summary = compute(holds, prices, determinate=5, passes=3)
    assert summary["required"] == {"vcpus": 3, "gib": 5}
    assert [(row["sku"], row["monthlyUSD"], row["monthlyUSDNPlus1"], row["displayMonthlyUSDNPlus1"])
            for row in summary["estimates"]] == [
        ("m7i.xlarge", "147.168", "294.336", "294"),
        ("g-4vcpu-16gb", "126.00", "252.00", "252"),
    ]
    assert all(row["planVariesByPassingHold"] for row in summary["estimates"])
    assert size(Fraction(7, 5), 4 * GIB) == {"vcpus": 2, "gib": 5}
    assert size(Fraction(7, 5) + Fraction(1, 10**15), 4 * GIB + 1) == {"vcpus": 3, "gib": 6}
    assert size(Fraction(0), 0) == {"vcpus": 1, "gib": 0}
    ec2 = [row for row in prices["rows"] if row["provider"] == "ec2"]
    digitalocean = [row for row in prices["rows"] if row["provider"] == "digitalocean"]
    assert price_plan(ec2, {"vcpus": 2, "gib": 8}) == (Fraction("73.584"), "m7i.large")
    assert price_plan(digitalocean, {"vcpus": 2, "gib": 8}) == (Fraction(63), "g-2vcpu-8gb")
    assert price_plan([digitalocean[0] | {"monthlyCapUSD": "90"}], {"vcpus": 2, "gib": 8}) == (
        Fraction("68.4375"), "g-2vcpu-8gb",
    )
    assert price_plan(ec2, {"vcpus": 3, "gib": 17}) == (Fraction("294.336"), "m7i.2xlarge")
    assert price_plan(ec2, {"vcpus": 33, "gib": 1}) is None
    assert compute(holds[:2], prices, determinate=5, passes=3)["unavailable"] == "incomplete-resource-coverage"
    assert compute([], prices, determinate=0, passes=0, skips=["high-rate-unavailable"])["unavailable"] == (
        "high-rate-unavailable"
    )


@pytest.mark.parametrize(("pilot_tenths", "reference_tenths"), [(None, 0), (124, 0), (125, 100), (629, 500), (750, 600)])
def test_high_rate_uses_exact_pilot_input(pilot_tenths, reference_tenths):
    assert high_reference_rate(pilot_tenths) == reference_tenths


def test_sizing_uses_elapsed_nanoseconds_and_proved_phase_peak():
    samples = [{"ordinal": i, "utcNS": 100 + timestamp, "offsetNS": timestamp, "cpuUS": cpu,
                "peakBytes": peak, "currentBytes": current}
               for i, (timestamp, cpu, peak, current) in enumerate([
                   (0, 0, 30, 16),
                   (1_000_000_000, 0, 30, 20),
                   (31_000_000_001, 21_000_000, 31, 25),
                   (32_000_000_000, 100_000_000, 100, 99),
               ])]
    assert sizing_evidence(samples, 101, 31_000_000_101) == {
        "busyCPUs": {"numerator": 21_000_000_000, "denominator": 30_000_000_001},
        "peakBytes": 31, "window": [1, 2],
    }
    samples[2]["peakBytes"] = 30
    assert sizing_evidence(samples, 101, 31_000_000_101) is None
    samples[2]["currentBytes"] = 30
    assert sizing_evidence(samples, 101, 31_000_000_101)["peakBytes"] == 30
    assert sizing_evidence(samples, 101, 31_000_000_100) is None


def test_deployment_summary_preserves_a_half_nanosecond_median():
    assert duration_summary([
        {"outcome": "success", "elapsedNS": 12}, {"outcome": "failed", "elapsedNS": 5},
        {"outcome": "success", "elapsedNS": 13},
    ]) == {"attempts": 3, "successes": 2, "medianNS": "12.5", "minNS": 12, "maxNS": 13}


def test_composer_selects_only_the_locked_production_provider():
    def locked(name, **extra):
        return {"name": name, "version": "1.0", "source": {"url": "https://example.com/pkg", "reference": "abc"}} | extra

    packages = composer({"require": {"php": "^8", "psr/log-implementation": "*"}}, {
        "packages": [locked("log/provider", provide={"psr/log-implementation": "1.0"}), locked("psr/log")],
        "packages-dev": [locked("test/runner")],
    })
    assert [(row["name"], row["direct"]) for row in packages] == [("log/provider", True), ("psr/log", False)]


def test_cargo_traverses_normal_edges_and_counts_normal_proc_macros():
    def edge(identity, kind):
        return {"pkg": identity, "dep_kinds": [{"kind": kind}]}

    nodes = [{"id": "entry", "deps": [edge("derive", None), edge("test", "dev"), edge("compiler", "build")]},
             {"id": "derive", "deps": [edge("parser", None)]}, {"id": "parser", "deps": []}]
    metadata = {"resolve": {"root": "entry", "nodes": nodes}, "packages": [
        {"id": name, "name": name, "version": "1.0", "source": "registry+https://example.com"}
        for name in ("derive", "parser", "test", "compiler")
    ]}
    assert {(row["name"], row["direct"]) for row in cargo_packages(metadata)} == {("derive", True), ("parser", False)}


def test_go_counts_reachable_modules_and_records_replacements():
    replaced = {"Path": "example.com/original", "Version": "v1.0.0",
                "Replace": {"Path": "example.com/fork", "Version": "v1.2.0"}}
    packages = go_packages([
        {"ImportPath": "entry/cmd", "Module": {"Main": True}, "Imports": ["fmt", "example.com/original/pkg"]},
        {"ImportPath": "fmt", "Standard": True},
        {"ImportPath": "example.com/original/pkg", "Module": replaced},
        {"ImportPath": "example.com/original/other", "Module": replaced},
        {"ImportPath": "example.com/transitive", "Module": {"Path": "example.com/transitive", "Version": "v2"}},
    ])
    assert [(row["name"], row["version"], row["direct"]) for row in packages] == [
        ("example.com/fork", "v1.2.0", True), ("example.com/transitive", "v2", False),
    ]
    assert packages[0]["replaces"] == ["example.com/original"]


@pytest.mark.parametrize("implementation", ["django", "fastapi"])
def test_python_counts_platform_lock_and_normalizes_production_roots(implementation):
    files = ROOT / "implementations" / implementation
    packages = python_packages((files / "requirements.in").read_text(), (files / "requirements.lock").read_text())
    by_name = {row["name"]: row for row in packages}
    assert by_name["celery"]["direct"] and not by_name["billiard"]["direct"]
    assert by_name["psycopg"]["direct"] and not by_name["psycopg-binary"]["direct"]
