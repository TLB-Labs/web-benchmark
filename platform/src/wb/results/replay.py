"""Rebuild a sealed workload and optionally execute it with fresh credentials."""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from wb.benchmark.catalog import Catalog
from wb.benchmark.plan_io import seal_capacity, slots
from wb.benchmark.reconcile import reconcile
from wb.benchmark.runner import pinned, run_attempt
from wb.benchmark.schedule import Phase, rate_tenths
from wb.benchmark.tokens import install_block, write_block
from wb.campaign.executor import interrupt_on_termination
from wb.campaign.state import campaign_lock
from wb.compliance_inputs import bind, committed_checkout, digest
from wb.dataset.storage import read_manifest
from wb.results.format import require, safe_child, write_json
from wb.results.samples import plan_row
from wb.runtime.entry import Entry, read_json
from wb.runtime.lifecycle import Lifecycle, transition_lock
from wb.runtime.services import digest_file

LOOPBACK = "http://127.0.0.1:18080"


def replay(bundle, attempt_id, root, dataset, output, *, tools=None, state=None, kind, prepare_only=False):
    attempt = bundle.attempts.get(attempt_id)
    require(attempt is not None, "attempt ID is absent from this result publication")
    plan = bundle.plans.get(attempt["planSha256"])
    require(plan is not None, "the attempt ended before a reproducible plan was bound")
    commit = committed_checkout(root)
    require(commit == bundle.campaign["harnessCommit"], "check out the pinned harness commit before replay")
    condition = bundle.conditions[attempt["conditionId"]]
    roster = bundle.campaign["entries"][condition["entry"]]
    entry_manifest = safe_child(root, roster["manifest"])
    require(digest_file(entry_manifest) == roster["manifestSha256"], "entry manifest differs from the result publication")
    dataset_path = safe_child(dataset, "manifest.json")
    require(digest_file(dataset_path) == plan["dataset"]["manifestSha256"], "dataset manifest differs from the sealed plan")
    dataset_manifest = read_manifest(root, dataset_path)
    require(all(dataset_manifest[key] == plan["dataset"][key] for key in ("scale", "revision")),
            "dataset revision differs from the sealed plan")
    require(not output.is_relative_to(root) and not output.exists(), "replay output must be new and outside the checkout")
    program = [Phase(phase["id"], rate_tenths(phase["rate"]), phase["seconds"]) for phase in plan["phases"]]
    require(prepare_only or tools is not None, "execution replay requires --k6-tools")
    if not prepare_only:
        binary, _ = pinned(root, tools, "k6-wb")
        if attempt["runner"]:
            require(digest_file(binary) == attempt["runner"].get("k6Sha256"), "k6 differs from the original attempt")
            script = Path(run_attempt.__code__.co_filename).with_name("replay.js")
            require(digest_file(script) == attempt["runner"].get("replaySha256"), "replay script differs from the original attempt")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix=".replay-") as temporary:
        work = Path(temporary) / "run"
        work.mkdir(mode=0o700)
        sealed = seal_capacity(root, work / "plan", int(plan["seed"]), plan["dataset"], program, Catalog(dataset),
                               stock_proof=plan["hasStockProof"])
        require(sealed["sha256"] == plan["sha256"], "regenerated plan SHA-256 differs from the recorded seal")
        for phase in sealed["phases"]:
            public_rows = bundle.stream("slot-plans", sealed["sha256"], phase["id"])
            for original, regenerated in zip(public_rows, slots(work / "plan", phase), strict=True):
                require(original == plan_row(sealed["sha256"], phase["id"], regenerated),
                        "regenerated plan differs from public slot samples")
        result = {
            "formatVersion": 1, "sourceCampaignId": bundle.campaign["campaignId"], "sourceAttemptId": attempt_id,
            "attemptId": None, "planSha256": sealed["sha256"], "commit": commit, "mode": "prepared",
        }
        write_json(work / "replay.json", result)
        work.rename(output)
    if prepare_only:
        return result, 0
    runtime = Lifecycle(root, state)
    entry = Entry(root, entry_manifest, condition["allocation"], runtime.state, runtime.pins)
    return execute(runtime, entry, output, root, tools, sealed, attempt, kind, result, dataset)


@contextmanager
def fresh_runtime(runtime, entry, dataset, attempt_id, bundle):
    try:
        with transition_lock():
            runtime.prepare(entry, scale=dataset["scale"], revision=dataset["revision"], bundle=bundle,
                            expected=dataset["manifestSha256"], verify=False)
            runtime.start(entry, scale=dataset["scale"], revision=dataset["revision"], owner=attempt_id)
            active = read_json(runtime.active)
        yield active
    finally:
        if runtime.active.is_file() and read_json(runtime.active)["id"] == attempt_id:
            with transition_lock(wait=60):
                if runtime.active.is_file() and read_json(runtime.active)["id"] == attempt_id:
                    runtime.stop(drain=False)


def execute(runtime, entry, output, root, tools, plan, original, kind, result, bundle):
    identity = uuid4().hex[:24]
    dataset = plan["dataset"]
    result.update(attemptId=identity, mode="execution-replay", exitCode=None)
    write_json(output / "replay.json", result)
    with interrupt_on_termination(), campaign_lock(), fresh_runtime(runtime, entry, dataset, identity, bundle) as active:
        snapshot = Path(active["snapshot"])
        if kind == "official":
            require(original["qualification"] is not None, "attempt has no bound frozen configuration for execution replay")
            configuration, _ = bind(runtime, active, official=dataset)
            require(digest(configuration) == original["qualification"]["configurationSha256"],
                    "live replay differs from the original frozen configuration")
        credentials = read_json(snapshot / "credentials.json")
        services = runtime.service_runtime(active, credentials)
        with TemporaryDirectory(dir=output, prefix=".tokens-") as private:
            block = Path(private) / "block.json"
            write_block(block, plan["users"])
            install_block(services.database(), block)

            def drain(code):
                if code == 0:
                    runtime.wait_queue(entry, entry.built_images(), services, timeout=120, require_clean=True,
                                       slice_name=runtime.slice(active).name)

            receipt = run_attempt(root, output / "plan", output / identity, tools, LOOPBACK, block=block,
                                  after_execution=drain)
            if receipt["exitCode"] == 0:
                effects = reconcile(output / "plan", output / identity, snapshot / "dataset-manifest.json",
                                    services.database(), services.object_store())
                write_json(output / "reconciliation.json", effects)
                result["reconciled"] = effects["reconciled"]
        result["exitCode"] = receipt["exitCode"]
        write_json(output / "replay.json", result)
    incomplete = any(phase["counts"]["unobserved"] or phase["counts"]["interrupted"] for phase in receipt["phases"])
    return result, 130 if result["exitCode"] == 130 else int(bool(result["exitCode"] or incomplete or not result["reconciled"]))
