from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from wb.campaign import snapshots as cache
from wb.campaign.executor import Executor
from wb.campaign.protocol import CLASSIFIER_VERSION, VERSION, classify
from wb.campaign.state import open_state, write_record
from wb.runtime import snapshots as runtime_snapshots
from wb.runtime.cgroups import ALLOCATIONS
from wb.runtime.entry import Entry, read_json, write_json
from wb.runtime.host import InvalidSetup
from wb.runtime.lifecycle import Lifecycle
from wb.runtime.services import digest_file

ROOT = Path(__file__).resolve().parents[2]
DATASET = {"scale": "enterprise", "revision": 2, "manifestSha256": "dataset"}
BUILD = {"key": "build", "images": {}}
PILOT_ENTRIES = (
    "axum/tokio", "django/gunicorn", "fastapi/uvicorn", "gin/net-http", "go/net-http", "laravel-go/net-http",
    "laravel/octane-frankenphp", "laravel/php-fpm", "laravel-rust/tokio", "loco/tokio",
    "symfony/frankenphp-worker", "symfony/php-fpm",
)


def test_disk_plan_fits_the_pilot_roster_and_fails_if_a_later_session_will_not_fit(tmp_path, monkeypatch, capsys):
    runtime = Lifecycle(ROOT, tmp_path / "runtime")
    keys = {}
    for identity in PILOT_ENTRIES:
        implementation, variant = identity.split("/")
        path = ROOT / "implementations" / implementation / "entries" / variant / "entry.yaml"
        for allocation in ALLOCATIONS:
            entry = Entry(ROOT, path, allocation, runtime.state, runtime.pins)
            keys[entry.id, allocation] = runtime_snapshots.campaign_key(entry, BUILD, DATASET)
    assert len(keys) == 36
    # Each Laravel baseline has a different PostgreSQL role limit from its scaling allocations.
    assert len(set(keys.values())) == 14
    manifest = {"entries": {entry for entry, _ in keys}, "blocks": [{"id": n} for n in range(1, 6)],
                "calibration": {"ceiling": 5000}, "referenceHigh": 0}
    plan = cache.disk_plan(manifest, keys)
    free = 727_700_000_000
    monkeypatch.setattr(cache, "disk_usage", lambda _: SimpleNamespace(free=free))
    cache.report_disk(plan, tmp_path / "campaign")
    assert [session["name"] for session in plan["sessions"]] == [
        "search", *(f"block-{n}" for n in range(1, 6)), *(f"overload-{n}" for n in range(1, 6)),
    ]
    peak = max(session["peakBytes"] for session in plan["sessions"])
    assert peak == 95_483_892_736
    manifest["referenceHigh"] = 4900
    assert max(stage["peakBytes"] for stage in cache.disk_plan(manifest, keys)["sessions"]) < 100_000_000_000
    assert "overload-5: peak" in capsys.readouterr().out
    free = peak - 1
    with pytest.raises(InvalidSetup, match="overload-5.*including the reserve"):
        cache.report_disk(plan, tmp_path / "campaign")


def fixture_entry(allocation, connections):
    return SimpleNamespace(
        id="fixture/entry", allocation=allocation, redis=False, pins={}, values={},
        resources={"postgresqlMaxConnections": connections}, built_images=lambda: BUILD,
        data={"environment": {role: {"settings": {}} for role in ("bookkeeping", "queueInspect")},
              "bookkeeping": {"command": {"image": "app", "argv": ["app", "bookkeeping"]}}, "queue": None},
    )


def test_snapshot_cache_reuses_on_mid_session_resume_and_evicts_after_last_use(tmp_path, monkeypatch):
    campaign = tmp_path / "campaign"
    runtime = Lifecycle(ROOT, tmp_path / "runtime")
    baseline = fixture_entry("baseline", 10)
    core = fixture_entry("core-scaling", 20)
    entries = {entry.allocation: entry for entry in (baseline, core)}
    keys = {(entry.id, entry.allocation): runtime_snapshots.campaign_key(entry, BUILD, DATASET)
            for entry in entries.values()}
    assert len(set(keys.values())) == 2
    manifest = {"id": "campaign", "protocolVersion": VERSION, "classifierVersion": CLASSIFIER_VERSION,
                "entries": [baseline.id], "allocations": list(entries),
                "blocks": [{"id": n, "seed": str(n)} for n in range(1, 6)],
                "calibration": {"ceiling": 5000}, "referenceHigh": 0}
    plan = cache.disk_plan(manifest, keys)
    created = []

    def prepare(runtime, entry, build, dataset, bundle, directory, owner, *, canonical=None):
        created.append(entry.allocation if canonical else "canonical")
        (runtime.state / "attempts" / owner).mkdir(parents=True)
        key = runtime_snapshots.campaign_key(entry, build, dataset)
        receipt = {
            "key": key, "archives": {}, "archiveBytes": {},
            "smoke": False, "dataset": dataset, "snapshotId": owner,
        }
        if canonical:
            delta = directory / "postgresql-delta.json"
            write_json(delta, runtime_snapshots.bookkeeping_delta(entry, key))
            receipt |= {
                "deltaSha256": digest_file(delta),
                "canonicalSnapshotId": read_json(canonical / "receipt.json")["snapshotId"],
                "canonicalReceiptSha256": digest_file(canonical / "receipt.json"),
            }
        write_json(directory / "receipt.json", receipt)

    monkeypatch.setattr(cache, "prepare_campaign_snapshot", prepare)
    monkeypatch.setattr(cache, "disk_usage", lambda _: SimpleNamespace(free=727_700_000_000))

    class Backend:
        def __init__(self, interrupt=False):
            self.cache = cache.SnapshotCache(campaign, runtime, DATASET, tmp_path / "bundle", plan)
            self.interrupt = interrupt

        def prepare(self, slot):
            self.cache.enter(cache.session_name(slot))
            self.snapshot, _ = self.cache.prepare(entries[slot["allocation"]], BUILD)

        def measure(self, slot, attempt, directory, **_):
            archive_id = read_json(self.snapshot / "receipt.json")["snapshotId"]
            write_record(directory / "restore.json", {"snapshotId": archive_id})
            if self.interrupt:
                raise KeyboardInterrupt
            return classify(foreground=True, queue=True), {}

        def cleanup(self, attempt, directory):
            pass

    with open_state(campaign, manifest=manifest) as state:
        state.seal("confirmation", {}, [("confirmation", 5, baseline.id, "baseline", 100, None),
                                        ("confirmation", 5, core.id, "core-scaling", 100, None)])
        state.seal("overload", {}, [("overload", 1, baseline.id, "baseline", 100, None)])
        first, second = state.slots("confirmation")
        backend = Backend()
        executor = Executor(state, backend, "first")
        executor.execute_slot(first)
        backend.interrupt = True
        with pytest.raises(KeyboardInterrupt):
            executor.execute_slot(second)
        assert created == ["canonical", "baseline", "core-scaling"]
        interrupted, = state.attempts(second["id"])

    with open_state(campaign) as state:
        backend = Backend()
        executor = Executor(state, backend, "resumed")
        executor.recover()
        assert cache.next_session(state) == "block-5"
        remaining = cache.remaining_evidence(state, "block-5")
        assert 0 < remaining < backend.cache.sessions["block-5"]["evidenceBytes"]
        free = backend.cache.reserve + remaining
        with monkeypatch.context() as limited_disk:
            limited_disk.setattr(cache, "disk_usage", lambda _: SimpleNamespace(free=free))
            assert backend.cache.enter("block-5", evidence=remaining) == free
        executor.execute_slot(first)
        executor.execute_slot(second)
        original, replacement = state.attempts(second["id"])
        assert replacement["replaces"] == original["id"] == interrupted["id"]
        assert read_json(executor.attempt_path(original["id"]) / "restore.json") == read_json(
            executor.attempt_path(replacement["id"]) / "restore.json")
        assert cache.next_session(state) == "overload-1"
        executor.execute_slot(state.slots("overload")[0])
        assert not (backend.cache.directory / keys[core.id, core.allocation]).exists()
        assert backend.cache.canonical.is_dir()
        assert created == ["canonical", "baseline", "core-scaling"]
        backend.cache.enter(cache.next_session(state))
        assert list(backend.cache.directory.iterdir()) == []
        assert len(list(backend.cache.receipts.glob("*.json"))) == 3


def test_cache_recovers_partial_preparation_without_cleaning_unrelated_runtime(tmp_path, monkeypatch):
    runtime = Lifecycle(ROOT, tmp_path / "runtime")
    snapshot = cache.SnapshotCache(tmp_path, runtime, DATASET, tmp_path / "bundle", {"sessions": [], "reserveBytes": 0})
    snapshot.pending.mkdir(parents=True)
    write_record(snapshot.pending / "owner.json", {"id": "preparation"})
    write_json(runtime.active, {"id": "other"})
    calls = []
    monkeypatch.setattr(cache, "remove_containers", lambda owner: calls.append(("containers", owner)))
    monkeypatch.setattr(cache.Services, "remove_volumes", lambda services: calls.append(("volumes", services.owner)))
    snapshot.recover()
    assert calls == [("containers", "preparation"), ("volumes", "preparation")]
    assert not snapshot.pending.exists()
    assert read_json(runtime.active) == {"id": "other"}


def test_resume_reuses_canonical_after_interrupted_delta_preparation(tmp_path, monkeypatch):
    runtime = Lifecycle(ROOT, tmp_path / "runtime")
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    entry = fixture_entry("baseline", 10)
    key = runtime_snapshots.campaign_key(entry, BUILD, DATASET)
    plan = {"sessions": [{"name": "search", "snapshots": [key], "evidenceBytes": 0}], "reserveBytes": 0}
    calls = []

    def prepare(runtime, entry, build, dataset, bundle, directory, owner, *, canonical=None):
        (runtime.state / "attempts" / owner).mkdir(parents=True)
        receipt = {"key": key, "archives": {}, "archiveBytes": {}, "dataset": dataset, "smoke": False,
                   "snapshotId": owner}
        if canonical:
            calls.append("delta")
            delta = directory / "postgresql-delta.json"
            write_json(delta, runtime_snapshots.bookkeeping_delta(entry, key))
            if calls.count("delta") == 1:
                write_json(runtime.active, {"id": owner})
                raise KeyboardInterrupt
            receipt |= {"deltaSha256": digest_file(delta),
                        "canonicalSnapshotId": read_json(canonical / "receipt.json")["snapshotId"],
                        "canonicalReceiptSha256": digest_file(canonical / "receipt.json")}
        else:
            calls.append("canonical")
        write_json(directory / "receipt.json", receipt)

    monkeypatch.setattr(cache, "prepare_campaign_snapshot", prepare)
    monkeypatch.setattr(runtime, "cleanup", lambda _: runtime.active.unlink())
    first = cache.SnapshotCache(campaign, runtime, DATASET, tmp_path / "bundle", plan)
    first.enter("search")
    with pytest.raises(KeyboardInterrupt):
        first.prepare(entry, BUILD)
    assert not first.pending.exists()
    assert not (first.directory / key).exists()
    assert not runtime.active.exists()

    resumed = cache.SnapshotCache(campaign, runtime, DATASET, tmp_path / "bundle", plan)
    resumed.enter("search")
    snapshot, _ = resumed.prepare(entry, BUILD)
    assert calls == ["canonical", "delta", "delta"]
    assert read_json(snapshot / "receipt.json")["canonicalSnapshotId"] == read_json(
        resumed.canonical / "receipt.json")["snapshotId"]


@pytest.mark.parametrize("corrupt", [None, "postgresql", "schema", "dataset", "queue"])
def test_entry_delta_preserves_preparation_checks(tmp_path, monkeypatch, corrupt):
    canonical = tmp_path / "canonical"
    prepared = tmp_path / "derived"
    canonical.mkdir()
    prepared.mkdir()
    manifest = canonical / "dataset-manifest.json"
    manifest.write_text("{}")
    logical = DATASET | {"manifestSha256": digest_file(manifest)}
    for service in ("postgresql", "rustfs"):
        (canonical / f"{service}.tar").write_text(service)
    write_json(canonical / "credentials.json", {})
    write_json(canonical / "receipt.json", {
        "archives": {name: digest_file(canonical / f"{name}.tar") for name in ("postgresql", "rustfs")},
        "dataset": logical, "snapshotId": "canonical", "smoke": False,
    })
    if corrupt == "postgresql":
        (canonical / "postgresql.tar").write_text("changed")
    calls = []

    def restore_archive(name, path, checksum):
        calls.append(("restore", name))
        if digest_file(path) != checksum:
            raise InvalidSetup(f"snapshot checksum mismatch for {name}")

    def archive(name, path):
        calls.append(("archive", name))
        path.write_text("archive")

    database = SimpleNamespace(verify_image=lambda _: None, psql=lambda *_: pytest.fail("canonical already analyzed"),
                               query=lambda _: "1")
    names = ["postgresql", "rustfs", "redis"]
    services = SimpleNamespace(
        names=names, name=lambda service: service, archive=archive, restore_archive=restore_archive,
        create_volumes=lambda: None, start=lambda: None, sql=lambda _: None,
        database=lambda: database, object_store=object,
        stop=lambda: {name: {"forced": False, "oom_killed": False, "code": 0}
                      for name in names},
    )
    runtime = SimpleNamespace(
        root=ROOT, active=tmp_path / "active", ci_without_slice=False,
        record=lambda *_, **__: {}, service_runtime=lambda *_: services,
        snapshot_archives=Lifecycle.snapshot_archives, entry_command=lambda *_, **__: calls.append("bookkeeping"),
        cleanup=lambda _: calls.append("cleanup"),
    )

    def schema_check(*_):
        calls.append("schema")
        return ["schema drift"] if corrupt == "schema" else []

    def verify_dataset(*_):
        calls.append("verify rows and objects")
        if corrupt == "dataset":
            raise InvalidSetup("dataset differs")

    def wait_queue(*_, **kwargs):
        assert kwargs["require_clean"]
        calls.append("queue")
        if corrupt == "queue":
            raise InvalidSetup("queue differs")

    runtime.wait_queue = wait_queue
    monkeypatch.setattr(runtime_snapshots, "check_host", lambda **_: None)
    monkeypatch.setattr(runtime_snapshots, "check_ports", lambda: None)
    monkeypatch.setattr(runtime_snapshots.schema, "check_schema", schema_check)
    prep = runtime_snapshots.preparation
    monkeypatch.setattr(prep, "read_manifest", lambda *_: {"scale": "enterprise", "revision": 2})
    monkeypatch.setattr(prep, "verify", verify_dataset)
    monkeypatch.setattr(prep, "database_footprint", lambda _: 2)
    monkeypatch.setattr(prep, "snapshot_checks", lambda *_: {"snapshot": "checks"})
    entry = fixture_entry("baseline", 10)
    entry.redis = True
    expected = {"postgresql": "snapshot checksum mismatch", "schema": "schema drift", "dataset": "dataset differs",
                "queue": "queue differs"}
    context = pytest.raises(InvalidSetup, match=expected[corrupt]) if corrupt else nullcontext()
    with context:
        runtime_snapshots.prepare_campaign_snapshot(runtime, entry, BUILD, logical, None, prepared, "derived",
                                                    canonical=canonical)
    receipt = prepared / "receipt.json"
    assert calls[-1] == "cleanup"
    if corrupt:
        assert not receipt.exists()
        assert not any(isinstance(call, tuple) and call[0] == "archive" for call in calls)
    else:
        assert calls == [("restore", "postgresql"), ("restore", "rustfs"), "bookkeeping", "schema",
                         "verify rows and objects", "queue", ("archive", "redis"), "cleanup"]
        assert sorted(path.name for path in prepared.glob("*.tar")) == ["redis.tar"]
        saved = read_json(receipt)
        assert saved["dataset"]["restoreChecks"] == {"snapshot": "checks"}
        assert Lifecycle.verify_snapshot(prepared, saved) == {
            "postgresql": canonical / "postgresql.tar", "rustfs": canonical / "rustfs.tar",
            "redis": prepared / "redis.tar",
        }
        assert saved["deltaSha256"] == digest_file(prepared / "postgresql-delta.json")
        runtime_snapshots.apply_delta(runtime, entry, BUILD, services, prepared, saved)
        assert calls[-1] == "bookkeeping"
        (prepared / "postgresql-delta.json").write_text("{}")
        with pytest.raises(InvalidSetup, match="PostgreSQL delta checksum mismatch"):
            Lifecycle(ROOT, tmp_path / "runtime").restore(entry, prepared, saved)
