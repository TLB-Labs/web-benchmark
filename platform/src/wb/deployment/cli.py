"""Command-line entry point for deployment measurements."""

import os
from pathlib import Path
import sys

from wb.dataset.model import DEFAULT_REVISION, REVISIONS
from wb.deployment.collect import collect
from wb.deployment.evidence import BUILD_REPEATS, START_REPEATS
from wb.runtime.entry import Entry
from wb.runtime.host import RuntimeFailure
from wb.runtime.lifecycle import Lifecycle, transition_lock


def add_commands(commands):
    parser = commands.add_parser("collect", help="Collect benchmark evidence")
    actions = parser.add_subparsers(dest="collect_action", required=True)
    deploy = actions.add_parser("deployment", help="Measure unranked build, start and deployment context")
    deploy.add_argument("entry", type=Path)
    deploy.add_argument("--root", type=Path, default=Path.cwd())
    deploy.add_argument("--state-dir", type=Path,
                        default=Path(os.environ.get("WB_STATE_DIR", Path.home() / ".local/state/web-benchmark")))
    deploy.add_argument("--output", type=Path, required=True)
    deploy.add_argument("--builds", type=int, choices=range(1, BUILD_REPEATS + 1), default=BUILD_REPEATS)
    deploy.add_argument("--starts", type=int, choices=range(1, START_REPEATS + 1), default=START_REPEATS)
    deploy.add_argument("--revision", type=int, choices=REVISIONS, default=DEFAULT_REVISION)
    deploy.set_defaults(run=deployment_command)


def deployment_command(args):
    try:
        with transition_lock():
            runtime = Lifecycle(args.root.resolve(), args.state_dir.resolve())
            entry = Entry(runtime.root, runtime.root / args.entry, "baseline", runtime.state, runtime.pins)
            collect(runtime, entry, args.output.resolve(), builds=args.builds, starts=args.starts, revision=args.revision)
    except (RuntimeFailure, OSError, ValueError, KeyError, TypeError) as error:
        print(f"wb collect deployment: {error}", file=sys.stderr)
        return 1
    print(f"Deployment evidence written to {args.output}.")
    return 0
