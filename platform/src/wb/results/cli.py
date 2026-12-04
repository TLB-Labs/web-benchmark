"""CLI for reporting, publishing, verifying and replaying result publications."""

import os
from pathlib import Path
import sqlite3
import sys

from wb.benchmark.plan_io import encode
from wb.results.format import json_file, match, require
from wb.runtime.host import RuntimeFailure


def add_commands(commands):
    def action(name, handler, help_text):
        parser = commands.add_parser(name, help=help_text)
        parser.set_defaults(run=lambda args: execute(name, handler, args))
        return parser

    report = action("report", report_command, "export campaign evidence and derive a result summary")
    report.add_argument("--campaign", required=True, type=Path)
    report.add_argument("--output", required=True, type=Path)
    report.add_argument("--root", type=Path, default=Path.cwd())
    report.add_argument("--prices", type=Path)
    report.add_argument("--deployment", type=Path, action="append", default=[],
                        help="Deployment receipt from wb collect deployment (repeat for each entry)")

    publish = action("publish", publish_command, "publish immutable result evidence or append a correction")
    publish.add_argument("--registry", required=True, type=Path, help="Git directory for manifests, corrections and catalog")
    publish.add_argument("--report", type=Path)
    publish.add_argument("--id")
    publish.add_argument("--gates", type=Path)
    publish.add_argument("--backup", type=Path)
    publish.add_argument("--append-correction", type=Path)
    targets = publish.add_mutually_exclusive_group()
    targets.add_argument("--local-release", type=Path)
    targets.add_argument("--github-release", metavar="OWNER/REPO", help="explicitly upload to precreated GitHub drafts")

    verify = action("verify", verify_command, "verify manifest digests, record links, sample accounting and summary")
    replay = action("replay", replay_command, "rebuild and run an attempt from verified publication evidence")
    for parser in (verify, replay):
        parser.add_argument("--manifest", required=True, type=Path)
        parser.add_argument("--assets", type=Path, help="local release root or downloaded flat artifacts")
        parser.add_argument("--scratch", type=Path, help="directory for verified temporary assets")
    replay.add_argument("--attempt", required=True)
    replay.add_argument("--root", type=Path, default=Path.cwd())
    replay.add_argument("--dataset", required=True, type=Path, help="portable dataset bundle matching the manifest")
    replay.add_argument("--output", required=True, type=Path)
    replay.add_argument("--k6-tools", type=Path)
    replay.add_argument("--prepare-only", action="store_true", help="verify and reconstruct the sealed plan without starting an entry")
    replay.add_argument("--state-dir", type=Path, default=Path(os.environ.get(
        "WB_STATE_DIR", Path.home() / ".local/state/web-benchmark",
    )))


def execute(name, handler, args):
    try:
        return handler(args) or 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, KeyError, TypeError, RuntimeFailure, sqlite3.Error) as error:
        message = str(error) if isinstance(error, (ValueError, RuntimeFailure)) else type(error).__name__
        print(f"wb {name}: {message}", file=sys.stderr)
        return 1


def report_command(args):
    from wb.results.publication import report

    result = report(args.root.resolve(), args.campaign.resolve(), args.output.resolve(), args.prices,
                    deployment_paths=args.deployment)
    print(encode({"executionSha256": result["executionSha256"], "assets": len(result["assets"])}), end="")


def publish_command(args):
    from wb.results.publication import append_correction, publish
    from wb.results.release import GitHubRelease, LocalRelease

    registry = args.registry.resolve()
    if args.append_correction:
        require(not any((args.report, args.id, args.gates, args.local_release, args.github_release, args.backup)),
                "a correction is a standalone operation")
        catalog = append_correction(registry, json_file(args.append_correction))
        print(f"Updated {catalog}.")
        return
    require(args.report and args.id and args.gates and (args.local_release or args.github_release),
            "provide --report, --id, --gates and one release target")
    gates = json_file(args.gates)
    backup = LocalRelease(args.backup.resolve()) if args.backup else None
    if args.github_release:
        require(match(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.github_release) and gates["kind"] == "official" and backup,
                "GitHub publication requires OWNER/REPO, official gates and a separate --backup")
        target = GitHubRelease(args.github_release)
    else:
        target = LocalRelease(args.local_release.resolve())
        require(backup is None or backup.root != target.root, "backup and local release must be separate")
    manifest = publish(args.report.resolve(), registry, args.id, gates, target, backup=backup)
    print(f"Published {manifest['id']} with {len(manifest['assets'])} verified assets.")


def verified(args):
    from contextlib import contextmanager
    from wb.results.publication import assets_at, manifest_checks, verify_publication

    @contextmanager
    def open_publication():
        manifest = manifest_checks(json_file(args.manifest))
        with assets_at(manifest, args.assets.resolve() if args.assets else None, scratch=args.scratch) as directory:
            yield manifest, verify_publication(manifest, directory)

    return open_publication()


def verify_command(args):
    with verified(args) as (manifest, bundle):
        print(f"Verified {manifest['id']} with {len(bundle.attempts)} attempts and {len(bundle.assets)} assets.")


def replay_command(args):
    from wb.results.replay import replay

    with verified(args) as (manifest, bundle):
        result, status = replay(bundle, args.attempt, args.root.resolve(), args.dataset.resolve(), args.output.resolve(),
                                tools=args.k6_tools, state=args.state_dir.resolve(), kind=manifest["kind"],
                                prepare_only=args.prepare_only)
        print(encode(result), end="")
        return status
