"""Commands to measure a registered equal sweep and freeze its selection."""

import argparse
import os
from pathlib import Path
import sqlite3
import sys

from wb.campaign.backend import calibration_input, entry_for
from wb.campaign.cli import state_directory
from wb.campaign.executor import interrupt_on_termination
from wb.campaign.protocol import CLASSIFIER_VERSION, VERSION, block_seed
from wb.campaign.state import campaign_lock, open_state, utc_now, write_record
from wb.compliance_inputs import committed_checkout, official_dataset
from wb.runtime.cgroups import ALLOCATIONS
from wb.runtime.entry import PROFILE, read_json
from wb.runtime.host import InvalidSetup, RuntimeFailure
from wb.runtime.lifecycle import Lifecycle
from wb.runtime.services import digest_file
from wb.tuning.freeze import FORMAT, digest, publish_receipt
from wb.tuning.protocol import FINAL_REPEATS, VERSION as TUNING_VERSION
from wb.tuning.sweep import Sweep, TuningBackend, evidence_refs


def add_commands(commands):
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument("entry", type=Path, help="Entry manifest relative to the checkout")
    parent.add_argument("--root", type=Path, default=Path.cwd())
    parent.add_argument("--state-dir", type=Path, default=state_directory())
    parent.add_argument("--profile", choices=(PROFILE,), default=PROFILE)
    parent.add_argument("--allocation", choices=ALLOCATIONS, required=True)

    command = commands.add_parser("tune", parents=[parent], help="Run or resume a registered equal tuning sweep")
    command.add_argument("--bundle", type=Path, required=True, help="Verified official dataset bundle")
    command.add_argument("--output", type=Path, required=True, help="Private sweep directory")
    command.add_argument("--seed", type=int, required=True, help="Shared tuning workload seed")
    command.add_argument("--calibration", type=Path, required=True, help="Confirmed calibration.json")
    command.add_argument("--refresh-calibration", type=Path, help="New confirmed calibration after a reboot")
    command.add_argument("--k6-tools", type=Path, required=True)
    command.set_defaults(run=checked(tune))

    command = commands.add_parser("freeze", parents=[parent], help="Freeze the configuration selected by a completed sweep")
    command.add_argument("--sweep", type=Path, required=True, help="Directory of the completed equal tuning sweep")
    command.set_defaults(run=checked(freeze))


def checked(command):
    def run(args):
        try:
            return command(args) or 0
        except KeyboardInterrupt:
            return 130
        except (OSError, ValueError, KeyError, RuntimeFailure, sqlite3.Error) as error:
            print(f"wb {args.command}: {error}", file=sys.stderr)
            return 1
    return run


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
    with interrupt_on_termination(), campaign_lock():
        runtime = Lifecycle(root, args.state_dir.resolve())
        entry = entry_for(runtime, args.entry, args.allocation)
        plan = sweep_plan(runtime, entry, args)
        new = None if (directory / "campaign.sqlite3").is_file() else (
            plan | {"id": os.urandom(12).hex(), "createdAt": utc_now()}
        )
        with open_state(directory, manifest=new) as state:
            if any(state.manifest.get(key) != value for key, value in plan.items()):
                raise InvalidSetup("resume with the exact registered sweep inputs")
            if (summary := state.milestone("sweep")) is None:
                session = os.urandom(12).hex()
                backend = TuningBackend(state, runtime, args.k6_tools.resolve(), session, args.refresh_calibration)
                sweep = Sweep(state, backend, session)
                sweep.executor.recover()
                backend.session_preflight()
                summary = sweep.run()
            write_record(directory / "sweep.json", summary)
    print(f"Completed sweep {summary['sweepId']}. Selected configuration {summary['selected']}.")
    print(directory / "sweep.json")


def frozen_record(state, entry):
    summary = state.milestone("sweep")
    plan = state.manifest
    if (summary is None or summary["formatVersion"] != TUNING_VERSION
            or summary["plan"] != plan or summary["sweepId"] != plan["id"]
            or plan["profile"] != PROFILE or plan["entries"] != {entry.id: entry.relative}
            or plan["allocations"] != [entry.allocation] or plan["registration"] != entry.registration
            or read_json(state.directory / "sweep.json") != summary):
        raise InvalidSetup("freeze requires the completed registered sweep for this entry, profile and allocation")
    if summary["attempts"] != evidence_refs(state, check_artifacts=True):
        raise InvalidSetup("retained attempts differ from the completed tuning sweep")
    selected = summary["selected"]
    if (type(selected) is not int or not 0 <= selected < len(summary["configurations"])
            or selected not in summary["finalists"] or summary["confirmed"][str(selected)]["rate"] is None):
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
        "sweepSha256": digest(summary), "selected": summary["selected"],
    }


def freeze(args):
    with campaign_lock():
        runtime = Lifecycle(args.root.resolve(), args.state_dir.resolve())
        entry = entry_for(runtime, args.entry, args.allocation)
        if entry.registration["frozen"]:
            raise InvalidSetup("the inline frozen configuration cannot be replaced")
        if runtime.active.exists():
            raise InvalidSetup("stop the active runtime before freezing")
        with open_state(args.sweep.resolve()) as state:
            sealed = publish_receipt(entry.receipt_path, frozen_record(state, entry))
    print(f"{sealed}  {entry.receipt_path}")
