"""Exercise the static assembly using the public records and publication tools."""

from pathlib import Path
from subprocess import run
import sys

from test_results import (
    ID, ROOT, SESSION, SHA, cli, dataset, deployment_fixture, gate_input, publication,
)

from wb.benchmark.catalog import Catalog
from wb.benchmark.observations import HEADER, NS, RECORD
from wb.benchmark.plan_io import encode, file_record, seal_capacity
from wb.benchmark.schedule import Phase, rate_tenths
from wb.campaign.executor import Executor
from wb.campaign.measurement import foreground_evidence
from wb.campaign.protocol import CLASSIFIER_VERSION, VERSION, classify
from wb.campaign.state import open_state, utc_now
from wb.compliance_inputs import digest
from wb.dataset.generator import generate
from wb.results.export import checkout_commit
from wb.results.format import json_file, write_json

ASSEMBLE = ROOT / "platform/scripts/assemble-site.py"
PRICES = ROOT / "platform/prices/2026-12-03.json"
PHP = {
    "laravel/php-fpm": (600, 650),
    "laravel/octane-frankenphp": (740, 780),
    "symfony/php-fpm": (670, 710),
    "symfony/frankenphp-worker": (690, 730),
}
CANDIDATE = "laravel-rust/tokio"


def assemble(registry, assets, output, *, ok=True):
    result = run((sys.executable, str(ASSEMBLE), "--registry", str(registry), "--assets", str(assets),
                  "--output", str(output)), capture_output=True, text=True, check=False)
    assert (result.returncode == 0) == ok, result.stdout + result.stderr
    return result.stdout + result.stderr


def test_assemble_copies_verified_bytes_and_excludes_withdrawn_edition(dataset, tmp_path):
    _, _, _, report_dir, gates = publication(tmp_path, dataset)
    registry, assets, output = (tmp_path / name for name in ("registry", "release", "web"))
    cli("publish", "--id", "synthetic-site", "--report", report_dir, "--gates", gates,
        "--local-release", assets, "--registry", registry)
    assemble(registry, assets, output)
    catalog = json_file(output / "catalog.json")
    assert catalog["publications"] == json_file(registry / "catalog.json")["publications"]
    assert CANDIDATE in catalog["site"]["inventory"]
    assert "index.html" in {path.name for path in output.iterdir()}

    [edition] = catalog["publications"]
    assert (output / edition["manifest"]).read_bytes() == (registry / edition["manifest"]).read_bytes()
    manifest = json_file(output / edition["manifest"])
    tag = manifest["assets"][0]["release"]
    receipt = output / "manifests/synthetic-site.sha256"
    assert len(receipt.read_text().splitlines()) == len(manifest["assets"])
    run(("sh", str(output / "verify.sh"), str(receipt)), cwd=output / "assets" / tag, check=True, capture_output=True)

    cli("publish", "--id", "synthetic-next", "--report", report_dir, "--gates", gates,
        "--local-release", assets, "--registry", registry)
    correction = tmp_path / "correction.json"
    write_json(correction, annotation("synthetic-site", "superseded", replacementPublicationId="synthetic-next"))
    cli("publish", "--registry", registry, "--append-correction", correction)
    history = tmp_path / "history"
    assemble(registry, assets, history)
    history_catalog = {item["id"]: item for item in json_file(history / "catalog.json")["publications"]}
    assert history_catalog["synthetic-site"]["status"] == "superseded"
    assert (history / edition["manifest"]).is_file()

    (assets / tag / "summary.json").write_text("{}")
    broken = tmp_path / "broken"
    assert "SHA-256 mismatch" in assemble(registry, assets, broken, ok=False)
    assert not broken.exists()

    write_json(correction, annotation("synthetic-site", "withdrawn"))
    cli("publish", "--registry", registry, "--append-correction", correction)
    replacement = tmp_path / "public"
    assemble(registry, assets, replacement)
    withdrawn = next(item for item in json_file(replacement / "catalog.json")["publications"] if item["id"] == "synthetic-site")
    assert withdrawn["status"] == "withdrawn" and withdrawn["summary"] is None
    assert not (replacement / "assets" / tag).exists()
    assert (replacement / "manifests/synthetic-next.json").is_file()
    assert not (replacement / edition["manifest"]).exists()


def annotation(identity, disposition, **fields):
    return {
        "id": f"{disposition}-example", "date": "2026-12-04", "author": "operator",
        "issue": "https://github.com/TLB-Labs/web-benchmark/issues/77",
        "evidenceSha256": SHA, "reason": "Synthetic site fixture", "disposition": disposition,
        "publicationId": identity, "entry": None, "allocation": None, "campaignId": None,
        "replacesCorrection": None, "replacementPublicationId": None,
    } | fields


def simulated_attempt(state, executor, slot, plan_path, plan, configuration, qualified,
                      latency, signal, *, replace=False, overload=None):
    attempt = state.begin(slot, SESSION)
    plan_ref = {"plan": f"plans/{plan_path.name}", "planSha256": plan["sha256"]}
    first = executor.attempt_path(attempt["id"])
    first.mkdir(parents=True)
    if replace:
        write_json(first / "plan-reference.json", plan_ref)
        executor.finish(slot, attempt, first, classify(invalid=("InvalidSetup",)), {}, 0)
        attempt = state.begin(slot, SESSION, attempt["id"])
        first = executor.attempt_path(attempt["id"])
        first.mkdir()

    write_json(first / "inputs.json", plan_ref | {"configuration": configuration, "qualification": qualified})
    output = first / "arrival"
    output.mkdir()
    anchor = 1_800_000_000 * NS
    scored = {}
    for spec in plan["phases"]:
        tenths = rate_tenths(spec["rate"])
        rows = []
        for ordinal in range(spec["slots"]):
            due = ordinal * 10 * NS // tenths
            rows.append(RECORD.pack(due + 987, due + 1234, due + latency, due + latency + 500,
                                    1234, 1, 23, 123, 200, 0, 0, 1, 1, 1, 3))
        trace = HEADER.pack(b"WBSLOTS1", spec["slots"], tenths, 10 * NS, anchor, spec["seconds"] * NS, 0, 1)
        (output / f"{spec['id']}.wbslots").write_bytes(trace + b"".join(rows))
        scored[spec["id"]] = foreground_evidence(plan_path, output, spec)

    cpu_us = 500_000 + latency // 150
    (first / "cgroups.jsonl").write_text("".join(encode({
        "unixNS": anchor + tick * NS, "monotonicNS": (120 + tick) * NS, "groups": {"application": {
            "cpu": {"usage_usec": (tick + 1) * cpu_us}, "memoryCurrentBytes": 2**29,
            "memoryPeakBytes": 2**29 if tick < 0 else 2**30,
        }},
    }) for tick in (-1, 0, 10, 20, 30, 35)))
    detail = {
        "validityInputs": signal, "phases": scored, "overload": overload or {},
        "resources": {"cpuMicroseconds": cpu_us, "peakBytes": 2**30},
        "phaseBoundaries": {"drainStartUnixNS": anchor + NS, "drainEndUnixNS": anchor + 35 * NS},
    }
    executor.finish(slot, attempt, first, classify(**signal), detail, 36)


def matrix_publication(destination, fixture):
    """A synthetic preview with the same exporter, native traces and publication gates as #75."""
    commit = checkout_commit(ROOT)
    selection = {"scale": "small", "revision": 2, "manifestSha256": file_record(fixture / "manifest.json")["sha256"]}
    entries = {entry: f"implementations/{entry.replace('/', '/entries/')}/entry.yaml" for entry in (*PHP, CANDIDATE)}
    configurations = {}
    qualifications = {}
    for entry in entries:
        configuration = {"entry": entry, "profile": "idiomatic-production", "allocation": "baseline",
                         "reviewedInputSha256": SHA}
        configurations[entry] = configuration
        qualifications[f"{entry}/baseline"] = {
            "attempt": digest({"entry": entry})[:24], "entryRevision": commit, "reviewedInputSha256": SHA,
            "configurationSha256": digest(configuration), "qualificationSha256": SHA, "suiteSha256": SHA,
        }
    campaign_dir = destination / "campaign"
    blocks = [{"id": block, "seed": str(72 + block), "entries": list(entries)} for block in range(1, 6)]
    manifest = {
        "id": ID, "createdAt": utc_now(), "protocolVersion": VERSION, "classifierVersion": CLASSIFIER_VERSION,
        "profile": "idiomatic-production", "commit": commit, "dataset": selection, "entries": entries,
        "seed": "72", "allocations": ["baseline"], "blocks": blocks, "qualified": qualifications,
        "pilotLowest": 900, "referenceHigh": 700,
    }
    with open_state(campaign_dir, manifest=manifest) as state:
        executor = Executor(state, None, SESSION)
        planner_input = Catalog(fixture)
        plans = {}
        for block in blocks:
            for order, entry in enumerate(entries):
                lower, upper = PHP.get(entry, (820, 900))
                scheduled = [("confirmation", lower), ("confirmation", upper), ("reference", 500)]
                if entry == CANDIDATE:
                    scheduled += [("reference", 100), ("reference", 700), ("overload", 570)]
                for group, rate in scheduled:
                    key = block["id"], group, rate
                    if key not in plans:
                        plan_path = campaign_dir / "plans" / f"{group}-{block['id']}-{rate}"
                        phases = [Phase("hold", rate, 1)] if group != "overload" else [
                            Phase("overload_base", rate, 1), Phase("overload_spike", 950, 1),
                            Phase("overload_recovery", rate, 1),
                        ]
                        plans[key] = plan_path, seal_capacity(ROOT, plan_path, int(block["seed"]), selection,
                                                              phases, planner_input)
                    with state.db:
                        slot = state.schedule(group, block["id"], entry, "baseline", rate)
                    ceiling = entry == CANDIDATE and group == "confirmation" and rate == upper
                    fails = group == "confirmation" and rate == upper and not ceiling
                    latency = ((280 if fails else (42, 68, 48, 61, 46)[order]) + block["id"] * 2) * 1_000_000
                    signal = {"foreground": not fails, "queue": True}
                    if ceiling:
                        signal["ceiling"] = "generator-limited"
                    overload = None
                    if group == "overload":
                        signal["overload"] = True
                        overload = {"spikeConfirmed": False}
                        if block["id"] < 5:
                            overload["recoverySeconds"] = 60 + 15 * block["id"]
                    simulated_attempt(state, executor, slot, *plans[key], configurations[entry],
                                      qualifications[f"{entry}/baseline"], latency, signal,
                                      replace=entry == CANDIDATE and group == "confirmation" and rate == upper and block["id"] == 3,
                                      overload=overload)
        state.seal("complete", {"finishedAt": utc_now()})

    report_dir = destination / "report"
    deployment = deployment_fixture(commit) | {
        "entry": CANDIDATE, "entryManifestSha256": file_record(ROOT / entries[CANDIDATE])["sha256"],
    }
    deployment_path = destination / "deployment.json"
    write_json(deployment_path, deployment)
    cli("report", "--campaign", campaign_dir, "--output", report_dir, "--prices", PRICES, "--deployment", deployment_path)
    gates = gate_input(report_dir, next(iter(qualifications.values())))
    prototype = gates["entries"][0]
    gates["entries"] = []
    for entry in sorted(entries):
        qualification = qualifications[f"{entry}/baseline"]
        gates["entries"].append(prototype | {"entry": entry,
                                             "configurationSha256": qualification["configurationSha256"],
                                             "qualification": qualification})
    receipt = destination / "gates.json"
    write_json(receipt, gates)
    registry, assets = destination / "registry", destination / "release"
    publish = ("publish", "--report", report_dir, "--gates", receipt, "--local-release", assets, "--registry", registry)
    cli(*publish, "--id", "synthetic-preview")
    correction = destination / "hold.json"
    write_json(correction, annotation("synthetic-preview", "hold", entry="symfony/frankenphp-worker", allocation="baseline"))
    cli("publish", "--registry", registry, "--append-correction", correction)
    return registry, assets


if __name__ == "__main__":
    directory = Path(sys.argv[1]).absolute()
    directory.mkdir(parents=True)
    fixture = directory / "small"
    generate(ROOT, fixture, "small", revision=2)
    registry, assets = matrix_publication(directory, fixture)
    print(assemble(registry, assets, directory / "web"), end="")


def test_comparison_vectors_match_python_analysis():
    from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
    from wb.results.analysis import ties

    vectors = json_file(Path(__file__).parent / "fixtures/comparison-vectors.json")

    def quotient(a, b, rounding):
        if a is None or not b:
            return None
        return str((Decimal(str(a)) / Decimal(str(b))).quantize(Decimal("0.01"), rounding=rounding))

    for item in vectors["capacity"]:
        a, b = item["candidate"], item["reference"]
        assert item["expected"] == {
            "lower": quotient(a["lower"], b["upper"], ROUND_FLOOR),
            "upper": quotient(a["upper"], b["lower"], ROUND_CEILING),
        }
    for item in vectors["latency"]:
        a, b = item["candidate"], item["reference"]
        assert item["expected"] == {
            "lower": quotient(a["min"], b["max"], ROUND_FLOOR),
            "median": quotient(a["median"], b["median"], ROUND_HALF_UP),
            "upper": quotient(a["max"], b["min"], ROUND_CEILING),
        }
    for item in vectors["ties"]:
        rows = [{"id": str(index), "executionGroup": "reference", "offeredRate": "50",
                 "allocation": "baseline", "determinate": 5, "metrics": {"p95NS": {"median": item[key]}}}
                for index, key in enumerate(("candidate", "reference"))]
        assert bool(ties(rows)) is item["expected"]
