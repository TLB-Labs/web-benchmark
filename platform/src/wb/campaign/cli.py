"""Campaign commands integrated with the capacity workload CLI."""

import os
from pathlib import Path
import sys

from wb.benchmark.schedule import rate_tenths
from wb.campaign.backend import LiveBackend, calibration_input, entry_for
from wb.campaign.executor import Executor, interrupt_on_termination
from wb.campaign.protocol import high_reference_rate, BLOCKS, CLASSIFIER_VERSION, VERSION, block_seed, shuffled
from wb.campaign.qualifications import retained_pass
from wb.campaign.snapshots import disk_plan, report_disk
from wb.campaign.state import campaign_lock, open_state, utc_now
from wb.compliance import locked_ledger
from wb.compliance_inputs import committed_checkout, official_dataset
from wb.runtime.cgroups import ALLOCATIONS
from wb.runtime.entry import PROFILE, encode, read_json
from wb.runtime.host import InvalidSetup
from wb.runtime.lifecycle import Lifecycle
from wb.runtime.services import digest_file
from wb.runtime.snapshots import bookkeeping_delta, campaign_key, check_delta_budget


def state_directory():
    return Path(os.environ.get("WB_STATE_DIR", Path.home() / ".local/state/web-benchmark"))


def planning_options(plan):
    plan.add_argument("--entry", type=Path, action="append", help="Entry manifest for a campaign (repeatable)")
    plan.add_argument("--allocation", choices=ALLOCATIONS, action="append",
                      help="Campaign allocation (default: all three)")
    plan.add_argument("--state-dir", type=Path, default=state_directory())
    plan.add_argument("--calibration", type=Path, help="Confirmed calibration.json for the campaign")
    plan.add_argument("--pilot-lowest", type=rate_tenths,
                      help="Lowest qualifying baseline sustainable rate from the pilot")


def run_options(command):
    command.add_argument("--resume", type=Path, required=True, metavar="CAMPAIGN")
    command.add_argument("--k6-tools", type=Path, required=True)
    command.add_argument("--state-dir", type=Path, default=state_directory())
    command.add_argument("--calibration", type=Path, help="New confirmed calibration after a reboot or host change")


def plan_campaign(args):
    if not args.calibration:
        raise ValueError("campaign planning requires --calibration")
    root = args.root.resolve()
    directory = args.output.resolve()
    if directory.is_relative_to(root):
        raise ValueError("campaign state belongs outside the checkout")
    runtime = Lifecycle(root, args.state_dir.resolve())
    commit = committed_checkout(root)
    bundle = args.bundle.resolve()
    logical = read_json(bundle / "manifest.json")
    if logical["scale"] not in ("enterprise", "growth"):
        raise ValueError("campaigns use the selected Enterprise or Growth dataset revision")
    dataset = official_dataset(root, logical["scale"], logical["revision"])
    if digest_file(bundle / "manifest.json") != dataset["manifestSha256"]:
        raise ValueError("campaign bundle differs from the published dataset revision bound to this checkout")
    allocations = list(dict.fromkeys(args.allocation or ALLOCATIONS))
    entries = {}
    qualified = {}
    frozen = {}
    snapshots = {}
    with locked_ledger() as (ledger, _):
        for path in args.entry:
            for allocation in allocations:
                entry = entry_for(runtime, path, allocation)
                if entry.id in entries and entries[entry.id] != entry.relative:
                    raise ValueError(f"duplicate entry ID {entry.id}")
                entries[entry.id] = entry.relative
                key = f"{entry.id}/{allocation}"
                frozen[key] = entry.freeze_reference()
                build = entry.built_images(load=False)
                snapshot_key = campaign_key(entry, build, dataset)
                check_delta_budget(len(encode(bookkeeping_delta(entry, snapshot_key))) + 1)
                snapshots[entry.id, allocation] = snapshot_key
                qualified[key] = retained_pass(ledger, entry, allocation, dataset)
    calibration = args.calibration.resolve()
    _, ceiling, _ = calibration_input(root, calibration)
    blocks = []
    for number in range(1, BLOCKS + 1):
        seed = block_seed(args.seed, number)
        blocks.append({"id": number, "seed": str(seed), "entries": shuffled(seed, "entries", sorted(entries))})
    manifest = {
        "id": os.urandom(12).hex(), "createdAt": utc_now(), "protocolVersion": VERSION,
        "classifierVersion": CLASSIFIER_VERSION, "profile": PROFILE, "commit": commit, "dataset": dataset,
        "bundle": str(bundle), "seed": str(args.seed), "entries": entries, "allocations": allocations, "blocks": blocks,
        "searchOrder": shuffled(args.seed, "search", ((entry, allocation)
                               for entry in sorted(entries) for allocation in allocations)),
        "calibration": {"path": str(calibration), "sha256": digest_file(calibration), "ceiling": ceiling},
        "qualified": qualified, "frozen": frozen,
        # Decimal rates are represented as integer tenths in the schedule.
        "referenceHigh": high_reference_rate(args.pilot_lowest),
        "pilotLowest": args.pilot_lowest,
    }
    manifest["disk"] = disk_plan(manifest, snapshots)
    report_disk(manifest["disk"], directory)
    with open_state(directory, manifest=manifest):
        pass
    print(f"Planned campaign {manifest['id']} in {directory}.")


def run_campaign(args):
    try:
        with interrupt_on_termination(), campaign_lock(), open_state(args.resume.resolve()) as state:
            root = args.root.resolve()
            if committed_checkout(root) != state.manifest["commit"]:
                raise InvalidSetup("resume with the committed checkout used to plan this campaign")
            runtime = Lifecycle(root, args.state_dir.resolve())
            runtime_binding = state.milestone("runtime")
            if runtime_binding is None:
                state.seal("runtime", {"stateDirectory": str(runtime.state)})
            elif runtime_binding["stateDirectory"] != str(runtime.state):
                raise InvalidSetup("resume with the runtime state directory used by this campaign")
            session = os.urandom(12).hex()
            backend = LiveBackend(state, runtime, args.k6_tools.resolve(), session, args.calibration)
            if state.milestone("complete") is not None:
                backend.release_snapshots()
                print(f"Campaign {state.manifest['id']} is already complete.")
                return 0
            executor = Executor(state, backend, session)
            executor.recover()
            backend.session_preflight()
            executor.run()
            backend.release_snapshots()
            print(f"Completed campaign {state.manifest['id']} in {state.directory}.")
    except KeyboardInterrupt:
        print("Campaign interrupted. Resume with the same campaign directory.", file=sys.stderr)
        return 130
    return 0
