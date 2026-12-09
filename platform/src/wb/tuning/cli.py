"""Commands to measure a registered equal sweep and freeze a configuration."""

import argparse
import os
from pathlib import Path
import sqlite3
import sys

from wb.campaign.backend import calibration_input, entry_for
from wb.campaign.cli import state_directory
from wb.campaign.executor import interrupt_on_termination
from wb.campaign.protocol import CLASSIFIER_VERSION, PROBE_SECONDS, VERSION, block_seed
from wb.campaign.state import campaign_lock, open_state, private_directory, utc_now, write_record
from wb.compliance_inputs import committed_checkout, official_dataset
from wb.manifest import load_entry
from wb.runtime.cgroups import ALLOCATIONS
from wb.runtime.entry import PROFILE, read_json
from wb.runtime.host import InvalidSetup, RuntimeFailure
from wb.runtime.lifecycle import Lifecycle
from wb.runtime.services import digest_file
from wb.tuning.freeze import FORMAT, digest, publish_receipt
from wb.tuning.protocol import (
    CONFIRMATION_WARMUP_SECONDS, FINAL_REPEATS, HOLD_SECONDS, MAX_STEP_DOWN_RATES, RATE_FLOOR,
    SHORT_WARMUP_SECONDS, STAGES,
    VERSION as TUNING_VERSION, baseline, baseline_seed_rate,
)
from wb.tuning.sweep import Sweep, TuningBackend, evidence_refs

TUNING_ERRORS = (OSError, ValueError, KeyError, RuntimeFailure, sqlite3.Error)


def add_commands(commands):
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument("--root", type=Path, default=Path.cwd())
    parent.add_argument("--state-dir", type=Path, default=state_directory())
    parent.add_argument("--profile", choices=(PROFILE,), default=PROFILE)

    command = commands.add_parser("tune", parents=[parent], help="Run or resume registered equal tuning sweeps")
    command.add_argument("entry", nargs="?", type=Path, help="Entry manifest relative to the checkout")
    command.add_argument("--allocation", choices=ALLOCATIONS)
    roster = command.add_mutually_exclusive_group()
    roster.add_argument("--all", action="store_true", help="Run every registered entry and allocation")
    roster.add_argument("--sweep", nargs=2, action="append", metavar=("ENTRY", "ALLOCATION"),
                        help="Run an entry and allocation in the roster (repeatable)")
    command.add_argument("--bundle", type=Path, required=True, help="Verified official dataset bundle")
    command.add_argument("--output", type=Path, required=True, help="Private sweep or roster directory")
    command.add_argument("--seed", type=int, required=True, help="Shared tuning workload seed")
    command.add_argument("--calibration", type=Path, required=True, help="Confirmed calibration.json")
    command.add_argument("--refresh-calibration", type=Path, help="New confirmed calibration after a reboot")
    command.add_argument("--k6-tools", type=Path, required=True)
    command.set_defaults(run=checked(tune))

    command = commands.add_parser("tune-plan", help="Estimate the wall time of registered tuning sweeps")
    command.add_argument("--root", type=Path, default=Path.cwd())
    command.add_argument("--entry", type=Path, action="append", help="Entry manifest relative to the checkout (repeatable)")
    command.add_argument("--allocation", choices=ALLOCATIONS, action="append", help="Allocation to include (repeatable)")
    command.set_defaults(run=checked(tune_plan))

    command = commands.add_parser("freeze", parents=[parent], help="Freeze a sweep selection or the registered baseline")
    command.add_argument("entry", type=Path, help="Entry manifest relative to the checkout")
    command.add_argument("--allocation", choices=ALLOCATIONS, required=True)
    source = command.add_mutually_exclusive_group(required=True)
    source.add_argument("--sweep", type=Path, help="Directory of the completed equal tuning sweep")
    source.add_argument("--baseline", action="store_true", help="Use the registered baseline without a tuning sweep")
    command.set_defaults(run=checked(freeze))


def checked(command):
    def run(args):
        try:
            return command(args) or 0
        except KeyboardInterrupt:
            return 130
        except TUNING_ERRORS as error:
            print(f"wb {args.command}: {error}", file=sys.stderr)
            return 1
    return run


def tune_plan(args):
    root = args.root.resolve()
    rows = []
    # Match the pilot-based assumptions in PR #165. Seeded searches may need fewer probes.
    overhead = 30 + 15  # Restore and other per-attempt work.
    probe_seconds = overhead + SHORT_WARMUP_SECONDS + PROBE_SECONDS
    comparison_seconds = overhead + SHORT_WARMUP_SECONDS + HOLD_SECONDS
    confirmation_seconds = overhead + CONFIRMATION_WARMUP_SECONDS + HOLD_SECONDS
    for _, entry, allocation, registration in registrations(root, args.entry, args.allocation):
        stages = [len(registration["stages"].get(stage, ())) for stage in STAGES]
        count = 1 + sum(stages)
        finalists = min(2, count)
        screening = count * 4 * probe_seconds
        confirmation = finalists * 2 * FINAL_REPEATS * confirmation_seconds
        step_down = finalists * MAX_STEP_DOWN_RATES * FINAL_REPEATS * confirmation_seconds
        # Each nonempty stage includes the incumbent. The two shortlist
        # passes can compare the whole pool and then the remaining pool.
        comparisons = [size + 1 for size in stages if size] + [size for size in (count, count - 1) if size >= 2]
        final_comparisons = finalists * FINAL_REPEATS if finalists == 2 else 0
        base = screening + confirmation
        high = base + len(comparisons) * probe_seconds + final_comparisons * comparison_seconds
        fallback = sum(comparisons) * comparison_seconds
        rows.append((f"{entry['implementation']}/{entry['id']}", allocation, count, base, high, fallback, step_down))
    if not rows:
        raise InvalidSetup("no registered tuning sweeps match the selection")
    print("Estimated machine-hours with four screening probes per configuration, up to one extra probe per "
          "stage or shortlist comparison and up to one common rate for the final comparison.")
    print("Includes a 30 s restore and 15 s overhead per trial. The total includes one 65 s session recheck.")
    print("The fallback allowance covers three-minute stage and shortlist holds at one common rate "
          "when passing probes are unavailable. Comparisons can try additional common rates.")
    print(f"The confirmation step-down allowance covers up to {MAX_STEP_DOWN_RATES} additional rates "
          "with equal finalist repeats if the initial candidates all fail.")
    print("Excludes retries, builds and snapshot preparation.")
    for entry, allocation, count, low, high, fallback, step_down in rows:
        print(f"{entry} {allocation}  {count} configurations  {low / 3600:.2f}–{high / 3600:.2f} h"
              f"  +{fallback / 3600:.2f} h fallback  +{step_down / 3600:.2f} h confirmation step-down")
    _, _, counts, lows, highs, fallbacks, step_downs = zip(*rows, strict=True)
    print(f"Total  {len(rows)} sweeps  {sum(counts)} configurations  "
          f"{(sum(lows) + 65) / 3600:.2f}–{(sum(highs) + 65) / 3600:.2f} h  "
          f"+{sum(fallbacks) / 3600:.2f} h fallback  +{sum(step_downs) / 3600:.2f} h confirmation step-down")


def registrations(root, entries=None, allocations=None):
    paths = sorted({root / path for path in entries}) if entries else sorted(
        root.glob("implementations/*/entries/*/entry.yaml"),
    )
    for path in paths:
        entry = load_entry(path)
        for allocation in dict.fromkeys(allocations or ALLOCATIONS):
            registration = entry["tuning"][PROFILE][allocation]
            if "stages" in registration:
                yield path, entry, allocation, registration


def sweep_plan(runtime, entry, args):
    if entry.receipt or entry.registration["frozen"]:
        raise InvalidSetup("changes to the frozen configuration are refused")
    if "stages" not in entry.registration:
        raise InvalidSetup("register tuning stages before measuring this entry and allocation")
    commit = committed_checkout(runtime.root)
    build = entry.built_images()
    bundle = args.bundle.resolve()
    dataset_path = bundle / "manifest.json"
    logical = read_json(dataset_path)
    if logical["scale"] not in ("enterprise", "growth"):
        raise InvalidSetup("use the official Growth or Enterprise dataset revision selected for the campaign")
    dataset = official_dataset(runtime.root, logical["scale"], logical["revision"])
    if dataset["manifestSha256"] != digest_file(dataset_path):
        raise InvalidSetup("tuning bundle differs from the official dataset revision")
    calibration = args.calibration.resolve()
    _, ceiling, _ = calibration_input(runtime.root, calibration, args.k6_tools.resolve())
    return {
        "tuningVersion": TUNING_VERSION, "protocolVersion": VERSION, "classifierVersion": CLASSIFIER_VERSION,
        "profile": args.profile, "commit": commit, "dataset": dataset, "bundle": str(bundle),
        "runtime": str(runtime.state), "entries": {entry.id: entry.relative}, "allocations": [entry.allocation],
        "seed": str(args.seed), "registration": entry.registration, "deploymentSha256": entry.deployment_sha256(build),
        "baselineSeedRate": baseline_seed_rate(entry.id, entry.allocation, dataset),
        "blocks": [{"id": block, "seed": str(block_seed(args.seed, block)), "entries": [entry.id]}
                   for block in range(1, FINAL_REPEATS + 1)],
        "calibration": {"path": str(calibration), "sha256": digest_file(calibration), "ceiling": ceiling},
    }


def tune(args):
    if os.environ.get("GITHUB_ACTIONS") == "true":
        raise InvalidSetup("measured tuning requires the idle benchmark machine")
    root = args.root.resolve()
    directory = args.output.resolve()
    if directory.is_relative_to(root):
        raise InvalidSetup("tuning evidence belongs outside the checkout")
    roster = args.all or args.sweep
    if roster and (args.entry or args.allocation):
        raise InvalidSetup("use --all, repeat --sweep ENTRY ALLOCATION, or supply ENTRY with --allocation")
    if not roster and (not args.entry or not args.allocation):
        raise InvalidSetup("supply an entry and allocation or select a roster")
    with interrupt_on_termination(), campaign_lock():
        runtime = Lifecycle(root, args.state_dir.resolve())
        if args.all:
            pairs = [(path, allocation) for path, _, allocation, _ in registrations(root)]
        elif args.sweep:
            pairs = [(Path(path), allocation) for path, allocation in args.sweep]
            if any(allocation not in ALLOCATIONS for _, allocation in pairs):
                raise InvalidSetup(f"choose a registered allocation from {', '.join(ALLOCATIONS)}")
        else:
            pairs = [(args.entry, args.allocation)]
        if not pairs:
            raise InvalidSetup("no registered tuning sweeps match the selection")
        entries = [entry_for(runtime, path, allocation) for path, allocation in pairs]
        if len({(entry.id, entry.allocation) for entry in entries}) != len(entries):
            raise InvalidSetup("each entry and allocation must appear once in the roster")
        if roster:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            private_directory(directory)
        session = os.urandom(12).hex()
        recheck = None

        def preflight(backend):
            nonlocal recheck
            recheck = backend.session_preflight(recheck)

        if not roster:
            return tune_one(runtime, entries[0], args, directory, session, preflight)

        sweeps = [{"entry": entry.id, "allocation": entry.allocation, "status": "pending"} for entry in entries]
        report = directory / "roster.json"
        write_record(report, {"sweeps": sweeps})
        for entry, result in zip(entries, sweeps, strict=True):
            try:
                tune_one(runtime, entry, args, directory / entry.id / entry.allocation, session, preflight)
            except TUNING_ERRORS as error:
                result.update(status="failed", reason=str(error))
                print(f"wb tune: {entry.id} {entry.allocation}: {error}", file=sys.stderr)
            else:
                result["status"] = "completed"
            write_record(report, {"sweeps": sweeps})
        print(report)
        return int(any(result["status"] == "failed" for result in sweeps))


def tune_one(runtime, entry, args, directory, session, preflight):
    plan = sweep_plan(runtime, entry, args)
    new = None if (directory / "campaign.sqlite3").is_file() else (
        plan | {"id": os.urandom(12).hex(), "createdAt": utc_now()}
    )
    with open_state(directory, manifest=new) as state:
        if any(state.manifest.get(key) != value for key, value in plan.items()):
            raise InvalidSetup("resume with the exact registered sweep inputs")
        if (summary := state.milestone("sweep")) is None:
            backend = TuningBackend(state, runtime, args.k6_tools.resolve(), session, args.refresh_calibration)
            sweep = Sweep(state, backend, session)
            sweep.executor.recover()
            preflight(backend)
            summary = sweep.run()
        write_record(directory / "sweep.json", summary)
    print(f"Completed sweep {summary['sweepId']}. Selected configuration {summary['selected']}.")
    print(directory / "sweep.json")


def frozen_record(state, entry):
    summary = state.milestone("sweep")
    plan = state.manifest
    if (summary is None or summary["formatVersion"] not in (1, 2, TUNING_VERSION)
            or summary["formatVersion"] != plan["tuningVersion"]
            or summary["plan"] != plan or summary["sweepId"] != plan["id"]
            or plan["profile"] != PROFILE or plan["entries"] != {entry.id: entry.relative}
            or plan["allocations"] != [entry.allocation] or plan["registration"] != entry.registration
            or read_json(state.directory / "sweep.json") != summary):
        raise InvalidSetup("freeze requires the completed registered sweep for this entry, profile and allocation")
    if summary["attempts"] != evidence_refs(state, check_artifacts=True):
        raise InvalidSetup("retained attempts differ from the completed tuning sweep")
    selected = summary["selected"]
    if (type(selected) is not int or not 0 <= selected < len(summary["configurations"])
            or selected not in summary["finalists"]):
        raise InvalidSetup("the tuning sweep does not contain a confirmed selection")
    rate = summary["confirmed"][str(selected)]["rate"]
    if type(rate) is not int or rate < RATE_FLOOR:
        raise InvalidSetup("the tuning sweep does not contain a confirmed selection")
    measured = summary["selectedInputs"]
    values = summary["configurations"][selected]["values"] | entry.resources["fixedSettings"]
    deployed = entry.deployment_sha256(entry.built_images(load=False))
    if (measured["deploymentSha256"] != deployed or plan["deploymentSha256"] != deployed or digest(measured["values"]) != digest(values)):
        raise InvalidSetup("selected tuning configuration differs from the deployed inputs")
    return {
        "formatVersion": FORMAT, "entry": entry.id, "profile": PROFILE, "allocation": entry.allocation, "values": values,
        "registrationSha256": digest(entry.registration), "deploymentSha256": deployed,
        "effectiveSha256": measured["effectiveSha256"], "sweepId": summary["sweepId"],
        "sweepSha256": digest(summary), "selected": selected, "bestPassingTuningRate": rate,
    }


def freeze(args):
    with campaign_lock():
        runtime = Lifecycle(args.root.resolve(), args.state_dir.resolve())
        entry = entry_for(runtime, args.entry, args.allocation)
        if entry.registration["frozen"]:
            raise InvalidSetup("the inline frozen configuration cannot be replaced")
        if runtime.active.exists():
            raise InvalidSetup("stop the active runtime before freezing")
        if args.baseline:
            record = {
                "formatVersion": FORMAT, "entry": entry.id, "profile": PROFILE, "allocation": entry.allocation,
                "source": "baseline", "values": baseline(entry.registration) | entry.resources["fixedSettings"],
                "registrationSha256": digest(entry.registration),
                "deploymentSha256": entry.deployment_sha256(entry.built_images(load=False)),
            }
        else:
            with open_state(args.sweep.resolve()) as state:
                record = frozen_record(state, entry)
        sealed = publish_receipt(entry.receipt_path, record)
    print(f"{sealed}  {entry.receipt_path}")
