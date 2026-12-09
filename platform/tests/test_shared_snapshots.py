from contextlib import nullcontext
from pathlib import Path
from shutil import copytree
from types import SimpleNamespace

import pytest

from wb.campaign import backend
from wb.deployment import collect
from wb.results import replay
from wb.runtime import lifecycle, snapshots
from wb.runtime.cgroups import ALLOCATIONS
from wb.runtime.entry import Entry, read_json, write_json
from wb.runtime.host import InvalidSetup
from wb.runtime.services import digest_file
from wb.tuning.sweep import TuningBackend

ROOT = Path(__file__).resolve().parents[2]
BUILD = {"key": "build", "images": {}}


@pytest.mark.parametrize("scale", ["enterprise", "small"])
def test_full_roster_shares_one_archive_set(tmp_path, monkeypatch, scale):
    runtime = lifecycle.Lifecycle(ROOT, tmp_path / "runtime")
    monkeypatch.setattr(lifecycle, "check_host", lambda **_: None)
    monkeypatch.setattr(lifecycle, "check_ports", lambda: None)
    monkeypatch.setattr(snapshots, "check_ports", lambda: None)
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    manifest = bundle / "manifest.json"
    manifest.write_text("dataset")
    digest = digest_file(manifest)
    prepared = []

    def prepare(runtime, entry, build, directory, owner, *, scale, revision, smoke,
                bundle=None, canonical=None, key=None):
        receipt = {"dataset": {"scale": scale, "revision": revision, "manifestSha256": digest},
                   "smoke": smoke, "snapshotId": owner, "archives": {}}
        write_json(directory / "credentials.json", {})
        if canonical is None:
            assert entry is None and build is None
            prepared.append("canonical")
            for service in snapshots.CANONICAL_SERVICES:
                archive = directory / f"{service}.tar"
                archive.write_text(service)
                receipt["archives"][service] = digest_file(archive)
            (directory / "dataset-manifest.json").write_bytes(manifest.read_bytes())
        else:
            prepared.append(entry.id)
            (directory / "dataset-manifest.json").hardlink_to(canonical / "dataset-manifest.json")
            delta = directory / snapshots.POSTGRES_DELTA
            write_json(delta, snapshots.bookkeeping_delta(entry, key))
            receipt.update(key=key, deltaSha256=digest_file(delta), bookkeepingSha256="bookkeeping",
                           canonicalSnapshotId=read_json(canonical / "receipt.json")["snapshotId"],
                           canonicalReceiptSha256=digest_file(canonical / "receipt.json"))
            if entry.redis:
                (directory / "redis.tar").write_text("redis")
                receipt["archives"]["redis"] = digest_file(directory / "redis.tar")
        write_json(directory / "receipt.json", receipt)

    monkeypatch.setattr(snapshots, "prepare_shared", prepare)
    canonical, selected = snapshots.ensure_canonical(
        runtime, scale=scale, revision=2, smoke=False, bundle=bundle, expected=digest,
    )
    assert selected == {"scale": scale, "revision": 2, "manifestSha256": digest}
    assert set(runtime.verify_snapshot(canonical, read_json(canonical / "receipt.json"))) == set(snapshots.CANONICAL_SERVICES)
    paths = set()
    pairs = 0
    for path in sorted(ROOT.glob("implementations/*/entries/*/entry.yaml")):
        for allocation in ALLOCATIONS:
            entry = Entry(ROOT, path, allocation, runtime.state, runtime.pins)
            snapshot, receipt = runtime.prepare(entry, scale=scale, build=BUILD, bundle=bundle, expected=digest)
            assert set(runtime.verify_snapshot(snapshot, receipt)) == set(snapshots.CANONICAL_SERVICES) | (
                {"redis"} if entry.redis else set()
            )
            assert (snapshot / "dataset-manifest.json").samefile(snapshot.parent / "canonical/dataset-manifest.json")
            paths.add(snapshot)
            pairs += 1
    assert pairs == 36
    # The Laravel baseline connection limits require separate entry deltas.
    assert len(paths) == 14
    assert len(prepared) == 15 and prepared[0] == "canonical"
    assert len(list(runtime.state.glob("snapshots/*/*/postgresql.tar"))) == 1
    assert len(list(runtime.state.glob("snapshots/*/*/rustfs.tar"))) == 1
    assert len(list(runtime.state.glob("snapshots/*/*/redis.tar"))) == 6

    delta_path = snapshot / snapshots.POSTGRES_DELTA
    delta_path.write_text("{}")
    with pytest.raises(InvalidSetup, match="delta checksum mismatch"):
        runtime.restore(entry, snapshot, receipt)


@pytest.mark.parametrize("smoke", [False, True])
def test_overlay_change_invalidates_canonical_archive(tmp_path, smoke):
    root = tmp_path / "repo"
    copytree(ROOT / "schema", root / "schema")
    copytree(ROOT / "platform", root / "platform", ignore=lambda _, names: set(names) & {".venv", "__pycache__"})
    copytree(ROOT / "contract", root / "contract")
    runtime = lifecycle.Lifecycle(root, tmp_path / "runtime")
    selection = {"scale": "small", "revision": 2, "smoke": smoke}
    before = snapshots.shared_directory(runtime, **selection)
    overlay = root / "schema/index-overlays/v2.json"
    overlay.write_text(overlay.read_text() + "\n")
    assert snapshots.shared_directory(runtime, **selection) != before


def test_live_tuning_prepares_the_trial_delta_before_measurement(tmp_path, monkeypatch):
    directory = tmp_path / "sweep"
    directory.mkdir()
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "manifest.json").write_text("dataset")
    dataset = {"scale": "enterprise", "revision": 2, "manifestSha256": digest_file(bundle / "manifest.json")}
    entry = SimpleNamespace(id="entry", allocation="baseline", tuning_values={"pool": 2}, built_images=lambda: BUILD)
    calls = []
    sweep = TuningBackend.__new__(TuningBackend)
    sweep.runtime = SimpleNamespace(root=ROOT, active=tmp_path / "active",
                                    prepare=lambda *args, **kwargs: calls.append((args, kwargs)))
    sweep.directory, sweep.dataset, sweep.bundle = directory, dataset, bundle
    sweep.catalog = SimpleNamespace(orgs={})
    sweep.program = lambda _: (72, 500, [])
    sweep.attempt_entry = lambda _: entry
    sweep.snapshots = None
    sweep.host_fingerprint = "host"
    sweep.reserve = 0
    sweep.validate_entry = lambda *_: None
    monkeypatch.setattr(backend, "seal_capacity", lambda *args, **kwargs: {"users": []})
    monkeypatch.setattr(backend, "write_block", lambda *args: None)
    monkeypatch.setattr(backend, "fingerprint", lambda: "host")
    monkeypatch.setattr(backend, "transition_lock", lambda **_: nullcontext())
    monkeypatch.setattr(backend, "check_ports", lambda: None)

    sweep.prepare({})
    assert calls == [((entry,), {"scale": "enterprise", "revision": 2, "bundle": bundle,
                                 "expected": dataset["manifestSha256"], "build": BUILD, "verify": False})]
    assert sweep.prepared[0] is entry


def test_cold_start_applies_delta_and_checks_queue_before_timing(tmp_path, monkeypatch):
    calls = []
    active = tmp_path / "active.json"
    write_json(tmp_path / "credentials.json", {})
    record = {"ingress": "ingress", "web": "web", "workers": ["worker"]}
    services = SimpleNamespace(start=lambda: calls.append("services"), database=lambda: "database")
    runtime = SimpleNamespace(
        root=ROOT, active=active, restore=lambda *_: record, service_runtime=lambda *_: services,
        slice=lambda _: SimpleNamespace(start=lambda: None),
        start_entry=lambda *_, **__: calls.append("create"),
        wait_queue=lambda *_, **__: calls.append("queue"),
        finish=lambda _: calls.append("finish"),
    )
    monkeypatch.setattr(collect.snapshots, "apply_delta", lambda *_: calls.append("delta"))
    monkeypatch.setattr(collect.preparation, "verify_restored_dataset", lambda *_: calls.append("data"))
    monkeypatch.setattr(collect, "issue_bearer", lambda *_: calls.append("bearer"))
    monkeypatch.setattr(collect, "timed_start", lambda *_: calls.append("timed") or {"outcome": "timeout"})

    manifest = {"coldStartProbe": {"path": "/probe", "expectedResponse": {}}}
    collect.cold_start(runtime, object(), BUILD, tmp_path, {}, manifest)
    assert calls == ["services", "delta", "data", "queue", "bearer", "create", "timed", "finish"]


def test_execution_replay_prepares_the_sealed_bundle_and_starts_fresh(tmp_path, monkeypatch):
    active = tmp_path / "active.json"
    bundle = tmp_path / "portable"
    entry = object()
    calls = []

    def start(actual, *, owner, **selection):
        assert actual is entry
        calls.append(("start", selection))
        write_json(active, {"id": owner})

    runtime = SimpleNamespace(active=active, start=start,
                              prepare=lambda _, **options: calls.append(("prepare", options)),
                              stop=lambda **_: active.unlink())
    monkeypatch.setattr(replay, "transition_lock", lambda **_: nullcontext())
    dataset = {"scale": "enterprise", "revision": 2, "manifestSha256": "sealed"}
    with replay.fresh_runtime(runtime, entry, dataset, "replay-id", bundle) as record:
        assert record["id"] == "replay-id"
    assert calls == [
        ("prepare", {"scale": "enterprise", "revision": 2, "bundle": bundle, "expected": "sealed", "verify": False}),
        ("start", {"scale": "enterprise", "revision": 2}),
    ]
    assert not active.exists()
