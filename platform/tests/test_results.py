from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from subprocess import run
import sys

import pytest

from wb.benchmark.catalog import Catalog
from wb.benchmark.observations import HEADER, NS, RECORD
from wb.benchmark.plan_io import encode, file_record, seal_capacity
from wb.benchmark.schedule import Phase
from wb.campaign.executor import Executor
from wb.campaign.measurement import foreground_evidence
from wb.campaign.protocol import CLASSIFIER_VERSION, VERSION, classify
from wb.campaign.state import open_state, utc_now
from wb.compliance_inputs import digest, official_dataset
from wb.dataset.generator import generate
from wb.deployment.evidence import campaign_context
from wb.results import samples
from wb.results.compute import compute, ratio
from wb.results.export import checkout_commit
from wb.results.format import json_file, write_json
from wb.results.redact import plan_inputs, slotsafe

ROOT = Path(__file__).resolve().parents[2]
ENTRY = "go/net-http"
ENTRY_FILE = "implementations/go/entries/net-http/entry.yaml"
ID = "c" * 24
SESSION = "a" * 24
SHA = "9" * 64
CANARY = "planted-private-fixture-secret"


def cli(*args, root=ROOT, ok=True):
    result = run((sys.executable, "-c", "from wb.cli import main; raise SystemExit(main())", *map(str, args)), cwd=root, capture_output=True,
                 text=True, check=False)
    assert (result.returncode == 0) == ok, result.stdout + result.stderr
    return result.stdout + result.stderr


@pytest.fixture(scope="module")
def dataset(tmp_path_factory):
    destination = tmp_path_factory.mktemp("results-dataset") / "small"
    generate(ROOT, destination, "small", revision=2)
    return destination


def synthetic(root, campaign_dir, dataset):
    seed = 72
    commit = checkout_commit(root)
    selection = official_dataset(root, "small", 2)
    assert selection["manifestSha256"] == file_record(dataset / "manifest.json")["sha256"]
    configuration = {
        "entry": ENTRY, "profile": "idiomatic-production", "allocation": "baseline",
        "images": {"app": {"image": f"sha256:{SHA}", "config": f"sha256:{SHA}"}},
        "processes": {"web": {"manifestDigest": f"sha256:{SHA}", "environment": {"WB_DATABASE_URL": CANARY}}},
        "reviewedInputSha256": SHA,
    }
    qualified = {"attempt": "d" * 24, "configurationSha256": digest(configuration), "reviewedInputSha256": SHA,
                 "entryRevision": commit, "qualificationSha256": SHA, "suiteSha256": SHA, "selectionSha256": None}
    manifest = {
        "id": ID, "createdAt": utc_now(), "protocolVersion": VERSION, "classifierVersion": CLASSIFIER_VERSION,
        "profile": "idiomatic-production", "commit": commit, "dataset": selection, "entries": {ENTRY: ENTRY_FILE},
        "seed": str(seed), "allocations": ["baseline"], "blocks": [{"id": 1, "seed": str(seed), "entries": [ENTRY]}],
        "qualified": {f"{ENTRY}/baseline": qualified}, "referenceHigh": 0,
    }
    with open_state(campaign_dir, manifest=manifest) as state:
        plan_path = campaign_dir / "plans" / "one-second"
        plan_dataset = {key: selection[key] for key in ("scale", "revision", "manifestSha256")}
        plan = seal_capacity(root, plan_path, seed, plan_dataset, [Phase("hold", 100, 1)], Catalog(dataset),
                             compress=True)
        with state.db:
            slot = state.schedule("reference", 1, ENTRY, "baseline", 100)
            state.schedule("overload", 1, ENTRY, "baseline", 0, "no-confirmed-sustainable-throughput")
        executor = Executor(state, None, SESSION)
        # The attempt aborted before measurement. Its replacement retains sample evidence.
        original = state.begin(slot, SESSION)
        first = executor.attempt_path(original["id"])
        first.mkdir(parents=True)
        write_json(first / "plan-reference.json", {"plan": "plans/one-second", "planSha256": plan["sha256"]})
        (first / "fixture-tokens.json").write_text(CANARY)
        executor.finish(slot, original, first, classify(interrupted=True), {"partial": True}, 0)
        replacement = state.begin(slot, SESSION, original["id"])
        second = executor.attempt_path(replacement["id"])
        second.mkdir()
        write_json(second / "inputs.json", {
            "plan": "plans/one-second", "planSha256": plan["sha256"], "configuration": configuration,
            "qualification": qualified, "provenance": {"commit": commit, "privateHost": CANARY},
        })
        output = second / "arrival"
        output.mkdir()
        anchor = 1_800_000_000 * NS
        rows = [
            RECORD.pack(tick + 987, tick + 1234, tick + 123_456_789, tick + 124_567_891,
                        1234, 1, 23, 123, 200, 0, 0, 1, 1, 1, 3)
            for tick in range(0, NS, NS // 10)
        ]
        (output / "hold.wbslots").write_bytes(
            HEADER.pack(b"WBSLOTS1", 10, 100, 10 * NS, anchor, NS, NS // 10, 1) + b"".join(rows)
        )
        (output / "k6.log").write_text(CANARY)
        (second / "queue.jsonl").write_text(encode({
            "unixNS": anchor, "kinds": {"notification": {"queued": 1, "rawBody": CANARY}, CANARY: {"queued": 23}},
            "authorization": CANARY,
        }))
        (second / "cgroups.jsonl").write_text("".join(encode({
            "unixNS": anchor + tick * NS, "monotonicNS": (120 + tick) * NS, "groups": {"application": {
                "cpu": {"usage_usec": (tick + 1) * 700_000, "secret": CANARY}, "memoryCurrentBytes": 1024,
                "memoryPeakBytes": 1024 if tick < 0 else 2048,
            }}, "host": {"bootId": CANARY}, "credentials": {"password": CANARY},
        }) for tick in range(-1, 36)))
        (second / "services.jsonl").write_text(encode({
            "unixNS": anchor, "postgresql": {"database": {"xact_commit": 1}, "rows": [CANARY]},
            "signedUrl": CANARY,
        }))
        write_json(second / "teardown.json", {"invalid_setup": False, "error": CANARY,
                                              "exits": {CANARY: {"code": 0, "output": CANARY}}})
        write_json(second / "cgroups-before-warmup.json", {f"wb-{replacement['id']}-web": {
            "pid": 12, "limits": {f"/{CANARY}": {"memory.max": "4294967296", "credentials": CANARY}},
        }})
        signals = {"foreground": True, "queue": True, "peak_established": True}
        executor.finish(slot, replacement, second, classify(**signals), {
            "validityInputs": signals,
            "phases": {"hold": foreground_evidence(plan_path, output, plan["phases"][0], compressed=True)},
            "arbitraryEvidence": CANARY,
            "phaseBoundaries": {"drainStartUnixNS": anchor + NS, "drainEndUnixNS": anchor + 35 * NS},
        }, 2)
        state.seal("complete", {"finishedAt": utc_now()})
    return original["id"], replacement["id"], plan["sha256"], qualified


def gate_input(report_dir, qualified):
    receipt = json_file(report_dir / "report.json")
    [campaign] = json_file(report_dir / "campaign.json")
    return {
        "formatVersion": 1, "kind": "synthetic", "campaignId": ID, "campaignCommit": campaign["benchmarkCommit"],
        "datasetManifestSha256": campaign["dataset"]["manifestSha256"],
        "officialRun": {"verdict": "synthetic", "campaignRecordSha256": receipt["executionSha256"], "evidenceSha256": SHA},
        "entries": [{"entry": ENTRY, "allocation": "baseline", "status": "passed", "entryRevision": qualified["entryRevision"],
                     "reviewedInputSha256": SHA, "configurationSha256": qualified["configurationSha256"],
                     "review": {"sha256": SHA},
                     "qualification": {key: value for key, value in qualified.items() if value is not None},
                     "freeze": {"sha256": SHA}}],
    }



def deployment_fixture(commit):
    checksum = file_record(ROOT / ENTRY_FILE)["sha256"]
    image = {"manifestDigest": f"sha256:{SHA}", "layers": [{"digest": f"sha256:{SHA}", "bytes": 10}]}
    probe = {"startNS": 0, "finishNS": 2, "outcome": "correct"}
    return {
        "formatVersion": 1, "entry": ENTRY, "commit": commit, "profile": "idiomatic-production",
        "allocation": "baseline", "entryManifestSha256": checksum, "buildKey": SHA, "startedAt": utc_now(),
        "buildkitDigest": f"sha256:{SHA}", "builderCPUs": "0-5,12-17", "buildRepeats": 1, "startRepeats": 1,
        "dataset": {"scale": "small", "revision": 2, "manifestSha256": SHA, "probeSha256": SHA},
        "probePeriodNS": 100_000_000, "requestTimeoutNS": 5_000_000_000, "startDeadlineNS": 60_000_000_000,
        "linesOfCode": {"version": "2.10", "sha256": SHA, "files": []},
        "dependencies": {"ecosystem": "go", "packages": [], "files": {}},
        "images": {"app": image, "nginx": image},
        "builds": [{"outcome": "success", "elapsedNS": 1}],
        "starts": [{"outcome": "success", "elapsedNS": 2, "probes": [probe]}],
    }


def publication(tmp_path, dataset):
    attempt, replacement, plan, qualified = synthetic(ROOT, tmp_path / "campaign", dataset)
    report_dir = tmp_path / "report"
    deployment_path = tmp_path / "deployment.json"
    write_json(deployment_path, deployment_fixture(checkout_commit(ROOT)))
    cli("report", "--campaign", tmp_path / "campaign", "--output", report_dir,
        "--prices", ROOT / "platform/prices/2026-12-03.json", "--deployment", deployment_path)
    gates = tmp_path / "gates.json"
    write_json(gates, gate_input(report_dir, qualified))
    return attempt, replacement, plan, report_dir, gates


def test_publication_from_clean_checkout_with_redaction_and_replay(dataset, tmp_path):
    attempt, replacement, plan, report_dir, gates = publication(tmp_path, dataset)
    registry, assets = tmp_path / "registry", tmp_path / "release"
    publish = ("publish", "--id", "synthetic-1", "--report", report_dir, "--gates", gates,
               "--local-release", assets, "--registry", registry)
    assert "Published synthetic-1" in cli(*publish)
    manifest = registry / "manifests/synthetic-1.json"
    original_manifest = manifest.read_bytes()
    cli(*publish)
    assert original_manifest == manifest.read_bytes()
    index = json_file(report_dir / "attempt-index.json")["attempts"]
    assert index[attempt]["plan"] == index[replacement]["plan"]
    assert index[attempt]["outcome"] == []
    assert len(index[replacement]["outcome"]) == 1
    outcome = samples.pq.read_table(report_dir / index[replacement]["outcome"][0]).to_pylist()[0]
    assert (outcome["receiveUS"], outcome["receiveNSRemainder"], outcome["outcomeCode"]) == (123456, 789, "dispatched")
    assert len(json_file(report_dir / "phase.json")) == 8
    summary = json_file(report_dir / "summary.json")
    reference = next(row for row in summary["series"] if row["executionGroup"] == "reference")
    assert reference["applicationCompute"]["inputs"] == [
        {"attemptId": replacement, "busyCPUs": {"numerator": 7, "denominator": 10},
         "peakBytes": 2048, "window": [1, 31]},
    ]
    assert summary["deploymentContext"][ENTRY]["compressedImageBytes"] == {
        "perImage": {"app": 10, "nginx": 10}, "deduplicatedTotal": 10,
    }
    assert all(CANARY.encode() not in path.read_bytes() for path in report_dir.glob("*.json"))
    for path in report_dir.glob("*.parquet"):
        rows = samples.pq.read_table(path).to_pylist()
        assert CANARY not in encode(rows)
        assert (path.stat().st_size <= 1024**3)
    clone = tmp_path / "clean"
    run(("git", "clone", "--quiet", "--shared", "--no-checkout", str(ROOT), str(clone)), check=True)
    run(("git", "checkout", "--quiet", "--detach", checkout_commit(ROOT)), cwd=clone, check=True)
    assert "2 attempts" in cli("verify", "--manifest", manifest, "--assets", assets, root=clone)
    output = tmp_path / "rebuilt"
    assert plan in cli("replay", "--manifest", manifest, "--assets", assets, "--attempt", replacement,
                       "--dataset", dataset, "--output", output, "--prepare-only", root=clone)
    assert json_file(output / "plan/plan.json")["sha256"] == plan
    assert not any(row["name"].endswith("wbslots") for row in json_file(manifest)["assets"])


def test_publish_gates_and_corrections_hold_current_catalog(dataset, tmp_path):
    _, _, _, report_dir, gates = publication(tmp_path, dataset)
    registry, assets = tmp_path / "registry", tmp_path / "release"
    command = ("publish", "--report", report_dir, "--gates", gates, "--local-release", assets, "--registry", registry)
    original = json_file(gates)
    for changes, message in (
        ({"kind": "official"}, "official run receipt"),
        ({"entries": [original["entries"][0] | {"status": "pending"}]}, "schema violation"),
        ({"entries": [original["entries"][0] | {"configurationSha256": "8" * 64}]}, "differs from qualifying"),
    ):
        write_json(gates, original | changes)
        assert message in cli(*command, "--id", "synthetic-1", ok=False)
        assert not assets.exists()
    write_json(gates, original)
    cli(*command, "--id", "synthetic-1")
    correction = tmp_path / "correction.json"
    hold = {"id": "hold-1", "date": "2026-12-04", "author": "operator", "issue": "https://github.com/TLB-Labs/web-benchmark/issues/75",
            "evidenceSha256": SHA, "reason": "Synthetic review", "disposition": "hold", "publicationId": None,
            "entry": ENTRY, "allocation": "baseline", "campaignId": None, "replacesCorrection": None,
            "replacementPublicationId": None}
    write_json(correction, hold)
    add = ("publish", "--registry", registry, "--append-correction", correction)
    cli(*add)
    assert "active hold" in cli(*command, "--id", "synthetic-2", ok=False)
    assert json_file(registry / "catalog.json")["publications"][0]["entries"][0]["holds"] == ["hold-1"]
    write_json(correction, hold | {"id": "lift-1", "disposition": "lift-hold", "replacesCorrection": "hold-1"})
    cli(*add)
    cli(*command, "--id", "synthetic-2")
    assert len((registry / "corrections.jsonl").read_text().splitlines()) == 2
    cli("verify", "--manifest", registry / "manifests/synthetic-1.json", "--assets", assets)


def test_verify_digests_and_cross_file_links(dataset, tmp_path):
    _, replacement, _, report_dir, gates = publication(tmp_path, dataset)
    registry, assets = tmp_path / "registry", tmp_path / "release"
    cli("publish", "--id", "synthetic", "--report", report_dir, "--gates", gates,
        "--local-release", assets, "--registry", registry)
    manifest = registry / "manifests/synthetic.json"
    target = assets / "wb-results-synthetic-001/attempt-index.json"
    index = json_file(target)
    index["attempts"][replacement]["outcome"] = []
    write_json(target, index)
    command = ("verify", "--manifest", manifest, "--assets", assets)
    assert "SHA-256 mismatch" in cli(*command, ok=False)
    contents = json_file(manifest)
    next(row for row in contents["assets"] if row["name"] == target.name).update(file_record(target))
    write_json(manifest, contents)
    assert "index differs from shard coverage" in cli(*command, ok=False)


def test_publish_rejects_a_report_modified_after_export(dataset, tmp_path):
    _, _, _, report_dir, gates = publication(tmp_path, dataset)
    records = report_dir / "attempt.json"
    attempts = json_file(records)
    attempts[0]["resources"]["credentials"] = CANARY
    write_json(records, attempts)
    inventory = report_dir / "report.json"
    receipt = json_file(inventory)
    next(row for row in receipt["assets"] if row["name"] == records.name).update(file_record(records))
    write_json(inventory, receipt)
    assets = tmp_path / "release"
    result = cli("publish", "--id", "synthetic", "--report", report_dir, "--gates", gates,
                 "--local-release", assets, "--registry", tmp_path / "registry", ok=False)
    assert "outside the publication allowlist" in result
    assert CANARY not in result
    assert not assets.exists()


def test_shards_split_on_actual_file_size(tmp_path, monkeypatch):
    monkeypatch.setattr(samples, "MAX_ASSET_BYTES", 5500)
    rows = [{"attemptId": ID, "ordinal": i, "kind": "services", "utcUnixNS": i,
             "values": sha256(str(i).encode()).hexdigest()} for i in range(100)]
    writer = samples.Shards(tmp_path)
    names = writer.write("reference", "telemetry", ID, None, rows)
    assert len(names) > 1
    assert all((tmp_path / name).stat().st_size <= 5500 for name in names)
    assert [item["ordinal"] for name in names for item in samples.pq.read_table(tmp_path / name).to_pylist()] == list(range(100))


def test_slot_projection_keeps_fixture_refs_and_never_copies_payloads():
    slot = {
        "ordinal": 0, "operation": "updateWorkOrder", "organisationId": "1", "organisationSize": "local",
        "actor": {"userId": "2", "membershipId": "3", "role": "Manager", "token": CANARY},
        "guard": "editable_work_order", "status": 200, "method": "PATCH",
        "path": f"/organisations/1/work-orders/42?q={CANARY}&ignored={CANARY}",
        "body": {"version": 7, "title": CANARY, "password": CANARY},
        "headers": {"Authorization": CANARY, "Cookie": CANARY},
        "check": {"id": "42", "version": 8, "title": CANARY},
        "effect": {"id": "42", "kind": "work_order", "action": "updated", "objectKey": CANARY},
    }
    row = slotsafe(slot)
    assert row["targetId"] == 42
    assert row["inputs"]["request"] == {"version": 7}
    assert row["inputs"]["expected"] == {"id": "42", "version": 8}
    assert row["inputs"]["query"] == {"searchBytes": len(CANARY)}
    assert plan_inputs(row["inputs"]) == row["inputs"]
    assert CANARY not in encode(row)



def test_shared_source_is_counted_once_per_implementation():
    commit = "a" * 40
    first = deployment_fixture(commit)
    second = first | {"entry": "go/other"}
    row = {"path": "implementations/go/service.go", "code": 12, "blank": 6, "comment": 2, "language": "Go",
           "sha256": SHA, "category": "source", "shared": True, "mixedProductionTest": False}
    first["linesOfCode"]["files"] = [row]
    campaign = {"benchmarkCommit": commit, "entries": {
        receipt["entry"]: {"manifestSha256": receipt["entryManifestSha256"]} for receipt in (first, second)
    }}
    summary = campaign_context(campaign, [first, second])
    assert summary["deploymentContext"][ENTRY]["linesOfCode"]["source"] == 12
    assert summary["implementationLinesOfCode"] == {
        "go": {"entries": [ENTRY, "go/other"], "source": 12, "configuration": 0}
    }


def test_compute_uses_eligible_hold_maxima_and_exact_price_arithmetic():
    holds = [{"attemptId": str(i), "busyCPUs": ratio(Fraction(cpu)), "peakBytes": 2**30} for i, cpu in enumerate(["0.7", "0.8", "1.5"])]
    prices = {"verifiedAt": "2026-12-03T00:00:00Z", "modelRevision": 1, "rows": [
        {"provider": "ec2", "vcpus": 2, "gib": 8, "usdPerHour": "0.10080", "monthlyCapUSD": None, "sku": "2x8"},
        {"provider": "ec2", "vcpus": 4, "gib": 16, "usdPerHour": "0.20160", "monthlyCapUSD": None, "sku": "4x16"},
        {"provider": "digitalocean", "vcpus": 4, "gib": 16, "usdPerHour": "0.18750", "monthlyCapUSD": "126",
         "sku": "do-4x16"},
    ]}
    result = compute(holds, prices, determinate=5, passes=3)
    assert result["required"] == {"vcpus": 3, "gib": 2}
    assert [row["monthlyUSD"] for row in result["estimates"]] == ["147.168", "126.00"]
    assert [row["monthlyUSDNPlus1"] for row in result["estimates"]] == ["294.336", "252.00"]
    assert compute(holds[:2], prices, determinate=5, passes=3)["unavailable"] == "incomplete-resource-coverage"
