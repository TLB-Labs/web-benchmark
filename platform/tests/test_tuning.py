import argparse
from contextlib import nullcontext
from fractions import Fraction
import json
from pathlib import Path
import runpy
from types import SimpleNamespace
import shutil

import pytest
from ruamel.yaml import YAML

from wb import compliance_inputs, contract, manifest
from wb.benchmark.schedule import Phase
from wb.campaign import backend as live
from wb.campaign.backend import LiveBackend
from wb.campaign.protocol import Probe, classify, next_probe
from wb.campaign.state import open_state
from wb.results import redact
from wb.results.format import validator
from wb.runtime.entry import Entry, PROFILE, ingress_revision, write_json
from wb.runtime.host import InvalidSetup
from wb.runtime.lifecycle import Lifecycle
from wb.runtime.services import digest_file
from wb.runtime.snapshots import campaign_key
from wb.tuning import cli
from wb.tuning.freeze import digest, publish_receipt, reference, seal
from wb.tuning.protocol import Capacity, Resources, baseline, baseline_seed_rate, contenders, plan_stage, select
from wb.tuning.sweep import Sweep, TuningBackend, measured_capacity, tuning_probe

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "platform/tests/fixtures/valid-entry.yaml"
ENTRY = Path("implementations/fixture/entries/http/entry.yaml")


def test_plan_has_at_most_twelve_ordered_configurations():
    registration = {
        "knobs": {key: {"baseline": 0} for key in ("web", "db", "workers")},
        "stages": {
            "web": [{"web": value} for value in (1, 2, 3)],
            "database": [{"db": value} for value in (1, 2, 3)],
            "workers": [{"workers": value} for value in (1, 2, 3)],
            "interactions": [{"web": 0, "db": 0}, {"web": 0, "workers": 0}],
        },
    }
    carried = baseline(registration)
    seen = []
    for stage in ("baseline", "web", "database", "workers", "interactions"):
        new = plan_stage(registration, stage, carried, seen)
        seen.extend(new)
        carried = new[0]
    assert len(seen) == 12
    assert seen[4] == {"web": 1, "db": 1, "workers": 0}
    assert seen[7] == {"web": 1, "db": 1, "workers": 1}
    assert plan_stage(registration, "web", baseline(registration), seen) == []


def test_selection_follows_throughput_cpu_memory_and_baseline():
    capacities = {0: Capacity(950), 1: Capacity(1000), 2: Capacity(None)}
    assert select(contenders(capacities)) == 1  # Exactly 5% is a difference.
    capacities[0] = Capacity(951)
    tied = contenders(capacities)
    with pytest.raises(ValueError, match="common valid"):
        select(tied)
    assert select(tied, {0: Resources(Fraction(1), 301), 1: Resources(Fraction(2), 100)}) == 0
    assert select(tied, {0: Resources(Fraction(1), 110), 1: Resources(Fraction(1), 100)}) == 1
    assert select(tied, {0: Resources(Fraction(1), 104), 1: Resources(Fraction(1), 100)}) == 0
    assert select(contenders({2: Capacity(1000), 1: Capacity(1000)}),
                  {2: Resources(None, 104), 1: Resources(Fraction(1), 100)}) == 1
    assert select(contenders({0: Capacity(None), 1: Capacity(None)})) is None


def test_freeze_is_idempotent_for_identical_inputs_and_keeps_first_sweep(tmp_path):
    path = tmp_path / "freeze.json"
    record = {
        "formatVersion": 1, "entry": "fixture/http", "allocation": "baseline", "profile": PROFILE,
        "values": {"example": 1}, "registrationSha256": "1" * 64, "deploymentSha256": "2" * 64,
        "effectiveSha256": "3" * 64, "sweepId": "4" * 24, "sweepSha256": "5" * 64, "selected": 1,
    }
    seal = publish_receipt(path, record)
    assert publish_receipt(path, record | {"sweepId": "6" * 24, "selected": 0}) == seal
    assert json.loads(path.read_text())["sweepId"] == record["sweepId"]
    with pytest.raises(InvalidSetup, match="changes to the frozen configuration"):
        publish_receipt(path, record | {"values": {"example": True}})


def test_tuning_probe_steps_down_after_an_external_limit():
    assert tuning_probe(500, [Probe(500, None)], 60) == 250
    assert tuning_probe(500, [Probe(10, None)], 60) is None
    assert tuning_probe(500, [Probe(500, None)], 900) is None


def test_screening_seed_respects_pilot_scope_and_keeps_campaign_search():
    enterprise = {"scale": "enterprise", "revision": 2}
    assert baseline_seed_rate("laravel-go/net-http", "baseline", enterprise) == 1000
    assert baseline_seed_rate("fastapi/uvicorn", "baseline", enterprise) == 250
    assert baseline_seed_rate("fastapi/uvicorn", "core-scaling", enterprise) == 500
    assert baseline_seed_rate("fastapi/uvicorn", "baseline", enterprise | {"scale": "growth"}) == 500
    assert baseline_seed_rate("fastapi/uvicorn", "baseline", enterprise | {"revision": 3}) == 500
    assert tuning_probe(900, [], 0, seed_rate=1000) == 900
    assert tuning_probe(900, [], 871, seed_rate=300) is None
    assert tuning_probe(900, [Probe(300, True)], 60, seed_rate=300) == 600
    assert tuning_probe(900, [Probe(300, False)], 60, seed_rate=300) == 150
    assert tuning_probe(900, [Probe(300, True), Probe(600, False)], 120, seed_rate=300) == 450
    assert next_probe(900, [], 0) == 500


def test_tuning_program_leaves_scored_campaign_plans_unchanged(tmp_path):
    manifest = {"entries": {}, "dataset": {}, "bundle": "unused", "calibration": {"path": "unused"},
                "blocks": [{"seed": "72"}, {"seed": "73"}]}
    stock = [{"effective": 1200}, {"effective": 1000}]
    state = SimpleNamespace(manifest=manifest, directory=tmp_path, milestone=lambda _: stock)
    tuning = TuningBackend(state, None, None, "session")
    campaign = LiveBackend(state, None, None, "session")
    for kind, block, rate, warm_rate, warmup, hold in [
        ("search/1", 0, 50, 50, 20, 30),
        ("comparison/1", 0, 150, 100, 20, 30),
        ("comparison/1", 1, 150, 100, 20, 180),
        ("confirmation/1", 2, 600, 300, 60, 180),
        ("tiebreak/1", 2, 600, 300, 20, 180),
    ]:
        slot = {"pass": kind, "block": block, "rate": rate}
        block_index = max(block - 1, 0)
        ceiling = stock[block_index] if block else stock[1]
        assert tuning.program(slot) == (72 + block_index, ceiling, [
            Phase("warmup", warm_rate, warmup), Phase("hold", rate, hold),
        ])
    for kind, hold in (("search", 30), ("confirmation", 300), ("reference", 180), ("comparison", 180)):
        assert campaign.program({"pass": kind, "block": 2, "rate": 600}) == (73, stock[1], [
            Phase("warmup", 300, 60), Phase("hold", 600, hold),
        ])
    assert campaign.program({"pass": "overload", "block": 1, "rate": 1000}) == (72, stock[0], [
        Phase("warmup", 350, 60), Phase("overload_base", 700, 60), Phase("overload_spike", 1200, 60),
        Phase("overload_recovery", 700, 180),
    ])


def probe_observation(identity, rate, *, passed=True, **validity):
    return rate, classify(foreground=passed, queue=True, **validity).record(), {
        "attempt": {"id": f"{identity}-{rate}"}, "phases": {"hold": {"pooled": {"correct": 10}}},
        "resources": {"cpuMicroseconds": 20 if identity == 0 else 10, "peakBytes": 100},
        "validityInputs": validity,
    }, None


@pytest.mark.parametrize(("limit_rate", "validity", "failure_rate", "external"), [
    (2000, {"supporting": ("database-limited",)}, None, ("database-limited",)),
    (1500, {"supporting": ("database-limited", "storage-limited")}, None,
     ("database-limited", "storage-limited")),
    (1500, {"generator": ("cpu_headroom",), "supporting": ("database-limited",)}, None,
     ("database-limited", "generator-limited")),
    (1500, {"supporting": ("database-limited",)}, 1750, ()),
    (1500, {"supporting": ("database-limited",)}, 2500, ("database-limited",)),
    (750, {"supporting": ("database-limited",)}, None, ()),
    (4000, {"supporting": ("database-limited",)}, None, ()),
    (2000, {"ceiling": "stock-limited"}, None, ()),
    (2000, {"drops": True}, None, ()),
])
def test_only_an_external_limit_in_a_candidates_open_gap_can_tie(limit_rate, validity, failure_rate, external):
    observations = [probe_observation(0, limit_rate, **validity)]
    if failure_rate:
        observations.append(probe_observation(0, failure_rate, passed=False))
    capacities = {0: measured_capacity(1000, observations), 1: Capacity(2000), 2: Capacity(1200)}
    tied = contenders(capacities)
    assert tied[1] == {"reason": "within-five-percent"}
    if external:
        assert set(tied) == {0, 1}
        assert tied[0] == {"reason": "external-limit", "rate": limit_rate, "limits": external}
    else:
        assert set(tied) == {1}


@pytest.mark.parametrize("screening_blocked", [False, True])
def test_symfony_core_scaling_selects_four_children_on_confirmed_throughput(tmp_path, screening_blocked):
    manifest = {"entries": {"symfony/php-fpm": "entry.yaml"}, "allocations": ["core-scaling"], "registration": {}}
    sweep = Sweep(SimpleNamespace(manifest=manifest, directory=tmp_path), None, "session")
    screening = [probe_observation(2, 2000, supporting=("storage-limited",))] if screening_blocked else []
    sweep.screened = {2: (measured_capacity(1000, screening), ()), 4: (Capacity(2000), ())}
    holds = {
        2: {1000: [probe_observation(2, 1000)] * 2, 2000: [probe_observation(2, 2000, drops=True)] * 2},
        4: {2000: [probe_observation(4, 2000)] * 2,
            4000: [probe_observation(4, 4000, passed=False, supporting=("database-limited",))] * 2},
    }
    sweep.hold = lambda *_: pytest.fail("demonstrated throughput decides without a resource comparison")
    capacities, brackets = sweep.confirmation_results(holds)
    assert capacities[2].limits == (*sweep.screened[2][0].limits, "unresolved")
    assert capacities[4].limits == ("database-limited",)
    assert brackets["2"]["upper"] is None
    assert sweep.choose(capacities, confirmation=holds) == (4, None)


def test_final_comparison_records_the_confirmed_external_limit(tmp_path):
    manifest = {"entries": {"fixture/http": "entry.yaml"}, "allocations": ["baseline"], "registration": {}}
    sweep = Sweep(SimpleNamespace(manifest=manifest, directory=tmp_path), None, "session")
    sweep.screened = {0: (Capacity(1000), ()), 1: (Capacity(2000), ())}
    holds = {
        0: {1000: [probe_observation(0, 1000)] * 2,
            2000: [probe_observation(0, 2000, supporting=("database-limited",))] * 2},
        1: {1000: [probe_observation(1, 1000)] * 2, 2000: [probe_observation(1, 2000)] * 2},
    }
    sweep.hold = lambda *_: pytest.fail("both finalists have the two common holds")
    capacities, _ = sweep.confirmation_results(holds)
    winner, comparison = sweep.choose(capacities, confirmation=holds)
    assert winner == 1
    assert comparison["rate"] == 1000
    assert comparison["reasons"] == {
        "0": {"reason": "external-limit", "rate": 2000, "limits": ("database-limited",)},
        "1": {"reason": "within-five-percent"},
    }


def test_stage_comparison_uses_highest_shared_passing_probe(tmp_path):
    manifest = {"entries": {"fixture/http": "entry.yaml"}, "allocations": ["baseline"], "registration": {}}
    sweep = Sweep(SimpleNamespace(manifest=manifest, directory=tmp_path), None, "session")
    observations = {
        "search/0": [probe_observation(0, rate) for rate in (850, 900, 1000)],
        "search/1": [probe_observation(1, rate) for rate in (850, 900, 1040)] + [probe_observation(1, 1000, passed=False)],
    }
    sweep.observations = observations.__getitem__
    sweep.hold = lambda *_: pytest.fail("shared passing probes should satisfy the comparison")
    assert sweep.choose({0: Capacity(1000), 1: Capacity(1040)}) == (1, {
        "rate": 900, "probeAttempts": {"0": "0-900", "1": "1-900"},
        "reasons": {"0": {"reason": "within-five-percent"}, "1": {"reason": "within-five-percent"}},
        "resources": {"0": {"cpuMicrosecondsPerCompletion": "2", "peakBytes": 100},
                      "1": {"cpuMicrosecondsPerCompletion": "1", "peakBytes": 100}},
    })


@pytest.mark.parametrize(("already_failed", "extra_passes"), [(False, True), (False, False), (True, False)])
def test_shortlist_comparison_fills_one_missing_probe_or_runs_holds(tmp_path, already_failed, extra_passes):
    manifest = {"entries": {"fixture/http": "entry.yaml"}, "allocations": ["baseline"], "registration": {}}
    sweep = Sweep(SimpleNamespace(manifest=manifest, directory=tmp_path), None, "session")
    observations = {"search/0": [probe_observation(0, 1000)], "search/1": [probe_observation(1, 1040)]}
    if already_failed:
        observations["search/1"].append(probe_observation(1, 1000, passed=False))
    sweep.observations = observations.__getitem__
    holds = []

    def hold(identity, kind, block, rate):
        holds.append((identity, kind, block, rate))
        return probe_observation(identity, rate, passed=bool(block) or extra_passes)

    sweep.hold = hold
    winner, comparison = sweep.choose({0: Capacity(1000), 1: Capacity(1040)})
    assert winner == 1
    assert comparison["rate"] == 1000
    expected = [] if already_failed else [(1, "comparison", 0, 1000)]
    if extra_passes:
        assert comparison["probeAttempts"] == {"0": "0-1000", "1": "1-1000"}
    else:
        assert "probeAttempts" not in comparison
        expected.extend([(0, "comparison", 1, 1000), (1, "comparison", 1, 1000)])
    assert holds == expected


def test_final_comparison_uses_fresh_holds_if_only_one_finalist_has_the_rate(tmp_path):
    manifest = {"entries": {"fixture/http": "entry.yaml"}, "allocations": ["baseline"], "registration": {}}
    sweep = Sweep(SimpleNamespace(manifest=manifest, directory=tmp_path), None, "session")
    holds = []

    def hold(identity, kind, block, rate):
        holds.append((identity, kind, block, rate))
        detail = {"phases": {"hold": {"pooled": {"correct": 1}}}, "resources": {"cpuMicroseconds": 1, "peakBytes": 1}}
        return rate, classify(foreground=True, queue=True).record(), detail, None

    sweep.hold = hold
    confirmation = {0: {1000: []}, 1: {1040: []}}
    assert sweep.choose({0: Capacity(1000), 1: Capacity(1040)}, confirmation=confirmation)[0] == 0
    assert holds == [(identity, "tiebreak", block, 1000) for block in (1, 2) for identity in (0, 1)]


@pytest.mark.parametrize("passing_rate", [250, 10, None])
def test_sweep_confirms_below_failed_probe_candidates(tmp_path, passing_rate):
    registration = {
        "knobs": {"threads": {"baseline": 1}},
        "stages": {"web": [{"threads": 2}, {"threads": 3}]},
    }
    manifest = {
        "id": "sweep", "entries": {"fixture/http": "entry.yaml"}, "allocations": ["baseline"],
        "registration": registration, "blocks": [{"seed": "72"}, {"seed": "73"}],
        "protocolVersion": cli.VERSION, "classifierVersion": cli.CLASSIFIER_VERSION,
        "tuningVersion": cli.TUNING_VERSION, "baselineSeedRate": 1000,
    }
    directory = tmp_path / "sweep"

    class Backend:
        def prepare(self, slot):
            pass

        def measure(self, slot, attempt, directory, **_):
            kind, identity = slot["pass"].split("/")
            identity = int(identity)
            rate = slot["rate"]
            if kind == "search":
                passed = rate <= (500 if identity == 2 else 1000)
            elif kind == "comparison":
                passed = rate <= 250 or slot["block"] == 0
            else:
                assert kind == "confirmation"
                passed = passing_rate is not None and rate <= passing_rate
            write_json(directory / "inputs.json", {"configuration": {"identity": identity}})
            detail = {
                "phases": {"hold": {"pooled": {"correct": 10}}},
                "resources": {"cpuMicroseconds": (20, 10, 30)[identity], "peakBytes": 100},
            }
            return classify(foreground=passed, queue=passed, supporting=() if passed else ("database-limited",)), detail

        def cleanup(self, attempt, directory):
            pass

    with open_state(directory, manifest=manifest) as state:
        state.seal("stock", [{"effective": 5000}] * 2)
        sweep = Sweep(state, Backend(), "session", clock=lambda: 0)
        if passing_rate is None:
            with pytest.raises(InvalidSetup, match=r"1/s floor \(database-limited\)"):
                sweep.run()
            assert state.milestone("sweep") is None
        else:
            summary = sweep.run()
            assert summary["selected"] == 1 and summary["finalists"] == [1, 0]
            assert summary["stages"][1]["comparison"]["reasons"]["2"] == {
                "reason": "external-limit", "rate": 1000, "limits": ["database-limited"],
            }
            assert summary["shortlistComparisons"][0]["reasons"] == summary["stages"][1]["comparison"]["reasons"]
            assert summary["finalComparison"]["rate"] == passing_rate
            for identity in ("0", "1"):
                assert summary["confirmed"][identity] == {"rate": passing_rate, "limits": ["database-limited"]}
                assert summary["confirmationBrackets"][identity] == {
                    "lower": passing_rate, "upper": None, "width": None, "upperOpenReasons": ["database-limited"],
                }
            assert len(summary["attempts"]) == state.db.execute("SELECT count(*) FROM attempts").fetchone()[0]

        for identity in (0, 1):
            lower_rates = (250,) if passing_rate == 250 else (250, 125, 10)
            slots = state.slots(f"confirmation/{identity}")
            assert [(slot["rate"], slot["block"]) for slot in slots] == (
                [(rate, block) for block in (1, 2) for rate in (1000, 2000)]
                + [(rate, block) for rate in lower_rates for block in (1, 2)]
            )
            for slot in slots:
                attempt, = state.attempts(slot["id"])
                classification = state.outcome(attempt)
                assert classification["lower_bound"] == (slot["rate"] == passing_rate)
            assert not state.slots(f"tiebreak/{identity}")
        assert [(slot["block"], slot["rate"]) for slot in state.slots("comparison/0")] == [(1, 500), (1, 250), (0, 500)]
        assert [slot["rate"] for slot in state.slots("comparison/1")] == [250]
        assert [slot["rate"] for slot in state.slots("comparison/2")] == [250]


@pytest.fixture
def registered_entry(tmp_path):
    root = tmp_path / "repo"
    path = root / ENTRY
    path.parent.mkdir(parents=True)
    runtime_path = tmp_path / "runtime"
    for file in (
        *(path for path in contract.pinned_files(REPO) if path != contract.OPENAPI), contract.COVERAGE, "platform/services.lock.toml", "platform/uv.lock",
        "platform/toolchain.lock.toml", "platform/k6/lock.toml", "platform/pyproject.toml",
        "schema/runtime.sql", "schema/index-overlays/v2.json",
        *(path.relative_to(REPO) for path in (REPO / "platform/src/wb").glob("*.py")),
    ):
        destination = root / file
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / file, destination)
    (root / contract.OPENAPI).write_text("openapi: 3.1.2\ninfo: {version: '1.0.0'}\n")
    migrations = root / "schema/migrations"
    migrations.mkdir()
    (migrations / "0001_fixture.sql").write_text("-- fixture\n")
    runtime = Lifecycle(root, runtime_path)
    data = manifest.load_entry(FIXTURE)
    data["contract"] = {"version": contract.contract_version(manifest.load_entry(root / contract.OPENAPI)),
                        "sha256": contract.contract_digest(root)}
    data["images"]["nginx"].update({key: runtime.pins["nginx"][key] for key in ("image", "digest")})
    data["images"]["nginx"]["configRevision"] = ingress_revision("http")
    app = root / "implementations/fixture"
    for name in ("requirements.in", "requirements.lock", "Dockerfile", "queue.sql", "rls.sql", "clock.py",
                 "queue.py", "SOURCE.md"):
        (app / name).write_text(f"# fixture {name}\n")
    (app / "artifacts.lock").write_text("[artifacts]\n")
    (app / ".dockerignore").write_text("entries/*/entry.yaml\nentries/*/SOURCE.md\n")
    # Existing entries list their own manifest; review edits must not change the reviewed inputs.
    data["sourceFiles"]["configuration"].append(str(ENTRY))
    allocation = data["tuning"][PROFILE]["baseline"]
    allocation["knobs"].update({
        "threads": {"unit": "threads", "baseline": 2, "candidates": [4, 6]},
        "jobs": {"unit": "processes", "baseline": 1, "candidates": [2]},
    })
    allocation["stages"] = {
        "web": [{"threads": 4}], "database": [{"web-pool": 16}],
        "workers": [{"jobs": 2}], "interactions": [{"threads": 6, "web-pool": 16}],
    }
    data["environment"]["web"]["settings"]["THREADS"] = {"kind": "frozen", "value": "threads"}
    data["environment"]["workers"]["jobs"]["settings"]["JOBS"] = {"kind": "frozen", "value": "jobs"}
    # Frozen references must resolve at every allocation.
    for key in ("core-scaling", "memory-scaling"):
        data["resources"][PROFILE][key]["fixedSettings"].update({"threads": 2, "jobs": 1})
    def save():
        with path.open("w") as stream:
            YAML().dump(data, stream)
    save()
    return runtime, data, save


def test_plan_estimates_filtered_sweeps_without_runtime(registered_entry, capsys):
    runtime, _, _ = registered_entry
    commands = argparse.ArgumentParser()
    cli.add_commands(commands.add_subparsers(dest="command", required=True))
    args = commands.parse_args(["tune-plan", "--root", str(runtime.root), "--allocation", "baseline"])
    assert args.run(args) == 0
    output = capsys.readouterr().out
    assert "fixture/http baseline  5 configurations  1.16–1.59 h  +1.16 h fallback  +0.95 h confirmation step-down" in output
    assert "Total  1 sweeps  5 configurations  1.18–1.61 h  +1.16 h fallback  +0.95 h confirmation step-down" in output
    assert list(runtime.state.iterdir()) == []


def test_ci_uses_frozen_values_with_source_images(registered_entry, monkeypatch):
    runtime, _, _ = registered_entry
    entry = cli.entry_for(runtime, ENTRY, "baseline")
    values = entry.values | {"threads": 6, "jobs": 2}
    publish_receipt(entry.receipt_path, {
        "formatVersion": 1, "entry": entry.id, "profile": PROFILE, "allocation": entry.allocation,
        "registrationSha256": digest(entry.registration), "deploymentSha256": "1" * 64,
        "effectiveSha256": "2" * 64, "values": values, "selected": 1,
        "sweepId": "3" * 24, "sweepSha256": "4" * 64,
    })
    frozen = cli.entry_for(runtime, ENTRY, "baseline")
    with pytest.raises(InvalidSetup, match="restore the retained OCI archives"):
        frozen.build()
    archive = entry.directory / "app.oci.tar"
    archive.write_bytes(b"fixture OCI archive")
    build = {"key": entry.build_key(), "images": {"app": {
        "image": "fixture-image", "config": "fixture-config", "archive": archive.name,
        "sha256": digest_file(archive),
    }}}
    write_json(entry.build_path, build)
    with pytest.raises(InvalidSetup, match="deployed inputs differ"):
        frozen.built_images(load=False)

    monkeypatch.chdir(runtime.root)
    monkeypatch.setenv("WB_STATE_DIR", str(runtime.state))
    monkeypatch.setattr("sys.argv", ["ci_source_entry.py", str(ENTRY)])
    script = str(REPO / ".github/scripts/ci_source_entry.py")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(SystemExit):
        runpy.run_path(script, run_name="__main__")
    assert entry.receipt_path.exists()

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    runpy.run_path(script, run_name="__main__")
    ci_entry = cli.entry_for(runtime, ENTRY, "baseline")
    assert ci_entry.build_key() == entry.build_key()
    assert ci_entry.values == values
    assert ci_entry.environment("web", {"WB_DATABASE_URL": "private"}, redact=True)["THREADS"] == "6"
    assert ci_entry.built_images(load=False) == build
    archive.write_bytes(b"modified archive")
    with pytest.raises(InvalidSetup, match="OCI archive .* does not match its receipt"):
        ci_entry.built_images(load=False)
    record = Lifecycle(runtime.root, runtime.state, ci_without_slice=True).record(ci_entry, "running")
    assert record["ciWithoutSlice"] is True


@pytest.mark.parametrize("failure", [KeyboardInterrupt, InvalidSetup])
def test_roster_reuses_one_receipt_and_resumes_with_a_new_session(registered_entry, monkeypatch, tmp_path, failure):
    runtime, _, _ = registered_entry
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(cli, "campaign_lock", nullcontext)
    calibration = tmp_path / "confirmed.json"
    refreshed = tmp_path / "refreshed.json"
    write_json(calibration, {"host": {"bootId": "first"}})
    write_json(refreshed, {"host": {"bootId": "second"}})
    monkeypatch.setattr(cli, "sweep_plan", lambda _, entry, args: {
        "protocolVersion": cli.VERSION, "classifierVersion": cli.CLASSIFIER_VERSION,
        "commit": "commit", "entries": {entry.id: entry.relative}, "allocations": [entry.allocation],
        "dataset": {"scale": "enterprise", "revision": 2}, "bundle": str(args.bundle), "seed": "72",
        "calibration": {"path": str(calibration), "sha256": digest_file(calibration), "ceiling": 1000},
    })
    boot = "first"
    rechecks = []
    runs = []

    def calibrate(_, directory, tools, rates, **options):
        rechecks.append(directory)
        assert rates == [1000] and options["seconds"] == 30
        directory.mkdir()
        receipt = {"cleanRates": [100]}
        write_json(directory / "calibration.json", receipt)
        return receipt

    def sweep(state, backend, session):
        def run():
            allocation, = state.manifest["allocations"]
            runs.append(allocation)
            if allocation == "core-scaling" and runs.count(allocation) == 1:
                raise failure("no sustainable rate")
            summary = {"sweepId": state.manifest["id"], "selected": 0, "session": session}
            state.seal("sweep", summary)
            return summary

        return SimpleNamespace(executor=SimpleNamespace(recover=lambda: None), run=run)

    monkeypatch.setattr(cli, "Sweep", sweep)
    monkeypatch.setattr(live, "committed_checkout", lambda _: "commit")
    monkeypatch.setattr(live, "verify_image", lambda _: None)
    monkeypatch.setattr(live, "calibration_input", lambda _, path, tools: (
        json.loads(path.read_text()), 1000, [1000],
    ))
    monkeypatch.setattr(live, "fingerprint", lambda: {"bootId": boot})
    monkeypatch.setattr(live, "check_host_policy", lambda: None)
    monkeypatch.setattr(live, "shared_directory", lambda *_: tmp_path / "snapshots")
    monkeypatch.setattr(live, "preflight", lambda *_, **__: {})
    monkeypatch.setattr(live.LiveBackend, "establish_stock", lambda *_: None)
    monkeypatch.setattr(live, "transition_lock", lambda **_: nullcontext())
    monkeypatch.setattr(live, "check_ports", lambda: None)
    monkeypatch.setattr(live, "inspect", lambda _: None)
    monkeypatch.setattr(live, "load_observation", lambda: {"idle": True})
    monkeypatch.setattr(live, "calibrate", calibrate)
    parser = argparse.ArgumentParser()
    cli.add_commands(parser.add_subparsers(dest="command"))
    output = tmp_path / "roster"
    allocations = ("baseline", "core-scaling", "memory-scaling")
    if failure is InvalidSetup:
        selection = ["--all"]
        monkeypatch.setattr(cli, "registrations", lambda _: [(ENTRY, None, allocation, None) for allocation in allocations])
    else:
        selection = [flag for allocation in allocations for flag in ("--sweep", str(ENTRY), allocation)]
    command = ["tune", *selection, "--root", str(runtime.root), "--state-dir", str(runtime.state), "--bundle", str(tmp_path),
               "--output", str(output), "--seed", "72", "--calibration", str(calibration), "--k6-tools", str(tmp_path)]
    args = parser.parse_args(command)
    assert args.run(args) == (1 if failure is InvalidSetup else 130)
    first, = rechecks
    baseline = output / "fixture/http/baseline/sweep.json"
    core = output / "fixture/http/core-scaling"
    before = baseline.read_bytes()
    copied = core / "sessions" / first.parent.name / "calibration/calibration.json"
    assert copied.read_bytes() == (first / "calibration.json").read_bytes()
    environment = json.loads((copied.parent.parent / "environment.json").read_text())
    assert (copied.parent.parent / environment["recheckSource"]).resolve() == first / "calibration.json"
    roster = json.loads((output / "roster.json").read_text())["sweeps"]
    later = output / "fixture/http/memory-scaling/sweep.json"
    if failure is InvalidSetup:
        assert roster == [
            {"entry": "fixture/http", "allocation": "baseline", "status": "completed"},
            {"entry": "fixture/http", "allocation": "core-scaling", "status": "failed", "reason": "no sustainable rate"},
            {"entry": "fixture/http", "allocation": "memory-scaling", "status": "completed"},
        ]
        assert later.is_file()
    else:
        assert [row["status"] for row in roster] == ["completed", "pending", "pending"]
        assert not later.exists()

    boot = "second"
    assert args.run(args) == 1
    assert len(rechecks) == 1
    args = parser.parse_args([*command, "--refresh-calibration", str(refreshed)])
    assert args.run(args) == 0
    assert len(rechecks) == 2 and rechecks[-1].parent.name != first.parent.name
    assert baseline.read_bytes() == before and (core / "sweep.json").is_file()
    assert runs.count("baseline") == runs.count("memory-scaling") == 1
    assert runs.count("core-scaling") == 2
    assert [row["status"] for row in json.loads((output / "roster.json").read_text())["sweeps"]] == ["completed"] * 3

@pytest.mark.parametrize(("mutation", "message"), [
    ({"web": [{"threads": 3}]}, "uses an unregistered value"),
    ({"workers": [{"who": 2}]}, "references undeclared knob"),
    ({"database": [{"threads": 4, "web-pool": 8}]}, "must change one knob"),
    ({"web": [{"threads": i} for i in range(4)]}, "maxItems is 3"),
])
def test_invalid_registration(registered_entry, mutation, message):
    runtime, data, save = registered_entry
    data["tuning"][PROFILE]["baseline"]["stages"].update(mutation)
    save()
    errors = list(manifest.entry_errors(data, ENTRY, manifest.entry_validator()))
    assert any(message in error for error in errors), errors


class FixtureBackend(TuningBackend):
    interrupted = False
    clock = 0

    def session_preflight(self, recheck=None):
        if self.state.milestone("stock") is None:
            self.state.seal("stock", [{"effective": 2000}] * len(self.manifest["blocks"]))

    def prepare(self, slot):
        self.prepared = self.attempt_entry(slot)
        env = self.prepared.environment(
            "web", {"WB_DATABASE_URL": "private"}, redact=True,
        )
        assert env["POOL_SIZE"] == str(self.prepared.values["web-pool"])
        assert env["WB_DATABASE_URL"] is None

    def measure(self, slot, attempt, directory, *, max_seconds=None):
        self.clock += 30
        values = self.prepared.values
        if not FixtureBackend.interrupted and slot["pass"] == "search/1":
            FixtureBackend.interrupted = True
            raise KeyboardInterrupt
        threshold = 500
        if values["threads"] >= 4:
            threshold = 800
        if values["web-pool"] == 16:
            threshold = 1000
        passed = slot["rate"] <= threshold
        cpu = 50 if values["jobs"] == 2 else 100
        peak = 400 if values["threads"] == 6 else 500
        active = fixture_active(self.runtime, self.prepared, self.dataset)
        active["tuningValues"] = self.prepared.tuning_values
        configuration, _ = self.bind_attempt(active, self.prepared, self.prepared.built_images())
        write_json(directory / "inputs.json", {"configuration": configuration})
        detail = {"phases": {"hold": {"pooled": {"correct": 1000}}},
                  "resources": {"cpuMicroseconds": cpu, "peakBytes": peak}}
        return classify(foreground=passed, queue=True), detail

    def cleanup(self, attempt, directory):
        pass


def fake_build(entry, *, load=True):
    build = {"key": entry.build_key(),
             "images": {"app": {"image": "fixture-image", "config": "fixture-config", "sha256": "a" * 64}}}
    entry.verify_frozen_build(build)
    return build


def fixture_active(runtime, entry, dataset):
    snapshot = runtime.state / dataset["scale"]
    snapshot.mkdir(exist_ok=True)
    dataset_path = snapshot / "dataset-manifest.json"
    dataset_path.write_text(json.dumps({"scale": dataset["scale"], "revision": dataset["revision"]},
                                       separators=(",", ":")))
    receipt = {"smoke": False, "snapshotId": "1" * 24, "archives": {},
               "dataset": dataset | {"manifestSha256": digest_file(dataset_path)}}
    write_json(snapshot / "receipt.json", receipt)
    return {
        "entry": entry.relative, "allocation": entry.allocation, "snapshot": str(snapshot),
        "restore": {"receiptSha256": digest_file(snapshot / "receipt.json"), "snapshotId": receipt["snapshotId"],
                    "restoredDatasetChecksSeconds": 0, "deltaApplySeconds": 0},
        "buildKey": entry.build_key(), "ingress": "nginx", "web": "web", "workers": ["jobs"],
    }


def mock_runtime_binding(monkeypatch):
    monkeypatch.setattr(compliance_inputs, "committed_checkout", lambda _: "a" * 40)
    monkeypatch.setattr(compliance_inputs, "read_manifest", lambda root, path: json.loads(path.read_text()))
    monkeypatch.setattr(compliance_inputs, "resolved_topology", lambda *_: {"fixture": True})

    def processes(runtime, active, entry, build, snapshot):
        bindings = {"WB_DATABASE_URL": "private"}
        return {"web": {"environment": entry.environment("web", bindings, redact=True)}}, {}

    monkeypatch.setattr(compliance_inputs, "resolved_processes", processes)
    monkeypatch.setattr(Lifecycle, "slice", lambda *_: SimpleNamespace(verify=lambda _: {}))

    def prepared(runtime, entry, build, scale, revision):
        snapshot = runtime.state / scale
        return snapshot, json.loads((snapshot / "receipt.json").read_text())

    monkeypatch.setattr(Lifecycle, "prepared", prepared)


def test_freeze_registered_baseline_for_qualification_and_publication(registered_entry, monkeypatch):
    runtime, _, _ = registered_entry
    monkeypatch.setattr(cli, "campaign_lock", nullcontext)
    monkeypatch.setattr(Entry, "built_images", fake_build)
    mock_runtime_binding(monkeypatch)
    commands = argparse.ArgumentParser()
    cli.add_commands(commands.add_subparsers(dest="command", required=True))
    freeze = commands.parse_args(["freeze", str(ENTRY), "--root", str(runtime.root), "--state-dir", str(runtime.state),
                                  "--allocation", "baseline", "--baseline"])
    assert freeze.run(freeze) == 0
    entry = cli.entry_for(runtime, ENTRY, "baseline")
    record, checksum = entry.receipt
    frozen = entry.freeze_reference()
    assert frozen == {"source": "baseline", "configurationSha256": seal(record), "receiptSha256": checksum}
    assert entry.values == baseline(entry.registration) | entry.resources["fixedSettings"]
    assert freeze.run(freeze) == 0
    assert digest_file(entry.receipt_path) == checksum

    dataset = {"scale": "small", "revision": 2}
    active = fixture_active(runtime, entry, dataset) | {"frozen": frozen}
    manifest_path = Path(active["snapshot"]) / "dataset-manifest.json"
    monkeypatch.setattr(compliance_inputs, "official_dataset", lambda *_: dataset | {
        "manifestSha256": digest_file(manifest_path),
    })
    configuration, provenance = compliance_inputs.bind(runtime, active)
    published = redact.configuration(configuration, provenance)["frozen"]
    assert published == frozen
    campaign = validator("campaign")
    frozen_schema = campaign.evolve(schema=campaign.schema["properties"]["frozen"])
    assert frozen_schema.is_valid({"fixture/http/baseline": published})
    assert not frozen_schema.is_valid({"fixture/http/baseline": published | {"sweepId": "4" * 24}})

    for change in ({"sweepId": "4" * 24}, {"values": entry.values | {"threads": 4}}):
        invalid = record | change
        write_json(entry.receipt_path, invalid | {"configurationSha256": seal(invalid)})
        with pytest.raises(InvalidSetup, match="differs from its seal or registration"):
            cli.entry_for(runtime, ENTRY, "baseline")


def test_fixture_sweep_resume_freeze_resolution_and_binding(registered_entry, monkeypatch, tmp_path):
    runtime, data, save = registered_entry
    FixtureBackend.interrupted = False
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(cli, "campaign_lock", nullcontext)
    monkeypatch.setattr(Entry, "built_images", fake_build)
    mock_runtime_binding(monkeypatch)
    monkeypatch.setattr(cli, "TuningBackend", FixtureBackend)
    monkeypatch.setattr(cli, "Sweep", lambda state, backend, session: Sweep(
        state, backend, session, clock=lambda: backend.clock,
    ))
    monkeypatch.setattr(cli, "committed_checkout", lambda _: "a" * 40)
    monkeypatch.setattr(cli, "calibration_input", lambda *_: ({}, 2000, [2000]))
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    dataset_file = bundle / "manifest.json"
    dataset_file.write_text('{"scale":"growth","revision":2}')
    official = {"scale": "growth", "revision": 2, "manifestSha256": digest_file(dataset_file)}
    monkeypatch.setattr(cli, "official_dataset", lambda *_: official)
    calibration = tmp_path / "calibration.json"
    calibration.write_text("{}")
    commands = argparse.ArgumentParser()
    cli.add_commands(commands.add_subparsers(dest="command", required=True))
    directory = tmp_path / "sweep"
    common = [str(ENTRY), "--root", str(runtime.root), "--state-dir", str(runtime.state), "--allocation", "baseline"]
    tune = commands.parse_args(["tune", *common, "--bundle", str(bundle), "--output", str(directory),
                                "--seed", "72", "--calibration", str(calibration), "--k6-tools", str(tmp_path)])
    freeze = commands.parse_args(["freeze", *common, "--sweep", str(directory)])
    assert tune.run(tune) == 130
    assert freeze.run(freeze) == 1
    assert tune.run(tune) == 0
    sweep_path = directory / "sweep.json"
    summary = json.loads(sweep_path.read_text())
    assert summary["formatVersion"] == summary["plan"]["tuningVersion"] == cli.TUNING_VERSION == 3
    assert [item["stage"] for item in summary["configurations"]] == [
        "baseline", "web", "database", "workers", "interactions",
    ]
    assert [stage["carried"] for stage in summary["stages"]] == [0, 1, 2, 3, 4]
    seed_rates = [item["seedRate"] for item in summary["configurations"]]
    assert seed_rates[0] == 500
    assert seed_rates[1:] == [summary["screening"][str(identity)]["rate"] for identity in range(4)]
    assert summary["selected"] == 4
    assert summary["finalists"] == [4, 3]
    assert summary["finalComparison"]["rate"] == summary["confirmed"]["3"]["rate"]
    lower, upper = summary["screening"]["4"]["confirmationRates"]
    assert summary["confirmationBrackets"]["4"] == {
        "lower": lower, "upper": upper, "width": upper - lower, "upperOpenReasons": None,
    }
    attempts = {item["id"] for item in summary["attempts"]}
    for comparison in (summary["stages"][3]["comparison"], *summary["shortlistComparisons"]):
        assert set(comparison["probeAttempts"].values()) <= attempts
    with open_state(directory) as state:
        for identity, rate in enumerate(seed_rates):
            assert state.slots(f"search/{identity}")[0]["rate"] == rate
        assert all(not state.slots(f"tiebreak/{identity}") for identity in summary["finalists"])
    assert sum(item["replaces"] is not None for item in summary["attempts"]) == 1
    first = directory / "attempts" / summary["attempts"][0]["id"] / "inputs.json"
    original = first.read_text()
    first.write_text("{}")
    assert freeze.run(freeze) == 1
    first.write_text(original)
    assert freeze.run(freeze) == 0
    entry = cli.entry_for(runtime, ENTRY, "baseline")
    frozen = entry.receipt_path.read_bytes()
    assert entry.freeze_reference()["bestPassingTuningRate"] == summary["confirmed"]["4"]["rate"]
    assert entry.values == {"threads": 6, "jobs": 2, "web-pool": 16, "pool-timeout-ms": 3000}
    assert entry.environment("web", {"WB_DATABASE_URL": "private"}, redact=True)["THREADS"] == "6"
    assert cli.entry_for(runtime, ENTRY, "core-scaling").values["web-pool"] == 6
    assert freeze.run(freeze) == 0
    assert entry.receipt_path.read_bytes() == frozen
    assert tune.run(tune) == 1

    # Qualification identifies the exact freeze in both the live runtime
    # and its public result configuration without projecting private inputs.
    assert redact.frozen(reference(entry.receipt)) == entry.freeze_reference()
    active = fixture_active(runtime, entry, {"scale": "small", "revision": 2})
    active["frozen"] = entry.freeze_reference()
    small_manifest = runtime.state / "small" / "dataset-manifest.json"
    monkeypatch.setattr(compliance_inputs, "official_dataset", lambda *_: {
        "scale": "small", "revision": 2, "manifestSha256": digest_file(small_manifest),
    })
    configuration, provenance = compliance_inputs.bind(runtime, active)
    assert configuration["frozen"] == entry.freeze_reference()
    assert redact.configuration(configuration, provenance)["frozen"] == entry.freeze_reference()
    assert configuration["processes"]["web"]["environment"]["THREADS"] == "6"
    # The same binding can qualify Small and match an official campaign.
    growth = fixture_active(runtime, entry, official)
    growth["frozen"] = entry.freeze_reference()
    assert compliance_inputs.bind(runtime, growth, official=official)[0] == configuration
    receipt_path = Path(growth["snapshot"]) / "receipt.json"
    receipt = json.loads(receipt_path.read_bytes())
    receipt["key"] = campaign_key(entry, entry.built_images(), official)
    receipt.update(deltaSha256="d" * 64, canonicalSnapshotId="c" * 24, canonicalReceiptSha256="b" * 64)
    write_json(receipt_path, receipt)
    growth["restore"]["receiptSha256"] = digest_file(receipt_path)
    growth["campaignSnapshot"] = True

    def unexpected_prepared(*_):
        pytest.fail("campaign binding looked up a standalone prepared snapshot")

    with monkeypatch.context() as campaign_binding:
        campaign_binding.setattr(Lifecycle, "prepared", unexpected_prepared)
        assert compliance_inputs.bind(runtime, growth, official=official)[0] == configuration

    # Recording the review scope leaves the qualified configuration unchanged.
    data["review"]["findings"] = ["fixture finding"]
    save()
    assert compliance_inputs.bind(runtime, active)[0] == configuration

    monkeypatch.setattr(compliance_inputs, "official_dataset", lambda *_: {"manifestSha256": "0" * 64})
    with pytest.raises(InvalidSetup, match="Small snapshot differs"):
        compliance_inputs.bind(runtime, active)
    active["frozen"] = entry.freeze_reference() | {"selected": 3}
    with pytest.raises(InvalidSetup, match="running attempt differs"):
        compliance_inputs.bind(runtime, active)
    active["frozen"] = entry.freeze_reference()
    active["tuningValues"] = {"threads": 6, "jobs": 2, "web-pool": 16}
    with pytest.raises(InvalidSetup, match="running attempt differs"):
        compliance_inputs.bind(runtime, active)

    # A review-only manifest change can reuse exact deployed images.
    data["review"]["record"] = "implementations/fixture/SOURCE.md"
    save()
    assert cli.entry_for(runtime, ENTRY, "baseline").build_key() == entry.build_key()
    data["resources"][PROFILE]["baseline"]["postgresqlMaxConnections"] = 25
    save()
    with pytest.raises(InvalidSetup, match="deployed inputs differ"):
        cli.entry_for(runtime, ENTRY, "baseline").built_images()
    assert freeze.run(freeze) == 1
    entry.receipt_path.write_bytes(frozen.replace(b'"selected": 4', b'"selected": 3'))
    with pytest.raises(InvalidSetup, match="differs from its seal"):
        cli.entry_for(runtime, ENTRY, "baseline")
