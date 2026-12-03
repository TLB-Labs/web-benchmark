import os
from pathlib import Path
import sys

from wb.dataset.generator import generate
from wb.dataset.model import DEFAULT_REVISION, REVISIONS, SCALES
from wb.dataset.probe import issue_bearer
from wb.dataset.storage import read_manifest, verify
from wb.postgresql import PostgreSQL
from wb.runtime.entry import read_json
from wb.runtime.host import RuntimeFailure
from wb.runtime.services import BUCKET, REGION, S3_ENDPOINT, digest_file
from wb.s3 import S3


def add_commands(commands):
    parser = commands.add_parser("dataset", help="Generate and verify a dataset revision")
    actions = parser.add_subparsers(dest="dataset_action", required=True)
    commands = {
        "generate": actions.add_parser("generate", help="Generate a portable dataset bundle"),
        "verify": actions.add_parser("verify", help="Verify seeded PostgreSQL rows and RustFS objects"),
        "probe-token": actions.add_parser("probe-token", help="Issue the cold-start bearer on a disposable fixture copy"),
    }
    for action, command in commands.items():
        command.add_argument("--root", type=Path, default=Path.cwd(), help="Repository root")
        command.set_defaults(run=run_dataset)
    commands["generate"].add_argument("--scale", choices=SCALES, default="small")
    commands["generate"].add_argument("--revision", type=int, choices=REVISIONS, default=DEFAULT_REVISION,
                                      help=f"Dataset revision (default: {DEFAULT_REVISION})")
    commands["generate"].add_argument("--output", type=Path, required=True, help="New directory for the dataset bundle")
    verify_cmd = commands["verify"]
    verify_cmd.add_argument("--manifest", type=Path, help="Dataset manifest (defaults to the active snapshot manifest)")
    verify_cmd.add_argument("--state-dir", type=Path,
                            default=Path(os.environ.get("WB_STATE_DIR", Path.home() / ".local/state/web-benchmark")),
                            help="Private runtime state directory")
    commands["probe-token"].add_argument("--manifest", type=Path, required=True, help="Dataset manifest")
    for command in (verify_cmd, commands["probe-token"]):
        command.add_argument("--container", required=command is not verify_cmd,
                             help="Pinned PostgreSQL container (verify defaults to the active runtime)")
        command.add_argument("--database", default="postgres", help="Database when using --container")
        command.add_argument("--user", default="postgres", help="Preparation role when using --container")


def verify_active(args, root):
    from wb.runtime.lifecycle import Lifecycle, transition_lock

    with transition_lock():
        runtime = Lifecycle(root, args.state_dir.resolve())
        if not runtime.active.is_file():
            raise ValueError("start a prepared runtime or supply --container and --manifest")
        record = read_json(runtime.active)
        if record["phase"] != "running" or record["root"] != str(root):
            raise ValueError("the active runtime must be running from this checkout")
        snapshot = Path(record["snapshot"])
        keys = read_json(snapshot / "credentials.json")
        services = runtime.service_runtime(record, keys)
        manifest = args.manifest
        if manifest is None:
            receipt = read_json(snapshot / "receipt.json").get("dataset")
            if not receipt:
                raise ValueError("the active snapshot has no dataset")
            manifest = snapshot / "dataset-manifest.json"
            if digest_file(manifest) != receipt["manifestSha256"]:
                raise ValueError("snapshot dataset manifest checksum mismatch")
        verify(read_manifest(root, manifest), services.database(), services.object_store())


def run_dataset(args):
    root = args.root.resolve()
    try:
        if args.dataset_action == "generate":
            manifest = generate(root, args.output, args.scale, revision=args.revision)
            print(f"Generated {manifest['scale']}/v{manifest['revision']} in {args.output}.")
            return 0
        if args.container:
            if not args.manifest:
                raise ValueError("--container requires --manifest")
            database = PostgreSQL(args.container, args.database, args.user)
            database.verify_image(root)
            manifest = read_manifest(root, args.manifest)
            if args.dataset_action == "probe-token":
                print(issue_bearer(database, manifest))
                return 0
            store = S3(
                os.environ.get("WB_S3_ENDPOINT", S3_ENDPOINT), os.environ.get("WB_S3_REGION", REGION),
                os.environ.get("WB_S3_BUCKET", BUCKET), os.environ["WB_S3_ACCESS_KEY_ID"],
                os.environ["WB_S3_SECRET_ACCESS_KEY"],
            )
            verify(manifest, database, store)
        else:
            verify_active(args, root)
        print("Dataset verification passed.")
    except (RuntimeFailure, OSError, ValueError, KeyError, TypeError) as error:
        print(f"wb dataset {args.dataset_action}: {error}", file=sys.stderr)
        return 1
    return 0
