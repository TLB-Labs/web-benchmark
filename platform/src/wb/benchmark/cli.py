"""Capacity workload and campaign commands."""

from pathlib import Path
import sys
import sqlite3
import os

from wb.benchmark.calibration import calibrate
from wb.benchmark.catalog import Catalog
from wb.benchmark.plan_io import encode, open_plan, seal
from wb.benchmark.planner import Planner, StockError
from wb.benchmark.reconcile import reconcile
from wb.benchmark.runner import run_attempt, verify_caps
from wb.benchmark.schedule import phases, rate_tenths
from wb.benchmark.stock import stock_report
from wb.benchmark.tokens import install_block, write_block
from wb.campaign.cli import plan_campaign, planning_options, run_campaign, run_options
from wb.contract import contract_digest
from wb.postgresql import PostgreSQL
from wb.runtime.host import RuntimeFailure
from wb.runtime.services import digest_file
from wb.s3 import S3


def run(command):
    def checked(args):
        try:
            return command(args) or 0
        except KeyboardInterrupt:
            return 130
        except StockError as error:
            print(encode({"error": "insufficient_legal_stock", **error.evidence}), file=sys.stderr, end="")
        except (OSError, ValueError, KeyError, RuntimeFailure, sqlite3.Error) as error:
            print(f"wb benchmark: {error}", file=sys.stderr)
        return 1
    return checked


def add_commands(commands):
    bench = commands.add_parser("benchmark", help="plan and run campaigns or replay the capacity workload")
    actions = bench.add_subparsers(dest="benchmark_command", required=True)

    def action(name, handler, help_text):
        command = actions.add_parser(name, help=help_text)
        command.add_argument("--root", type=Path, default=Path.cwd())
        command.set_defaults(run=run(handler))
        return command

    plan = action("plan", plan_command, "plan a campaign or seal one capacity workload")
    plan.add_argument("--bundle", type=Path, required=True)
    plan.add_argument("--output", type=Path, required=True)
    plan.add_argument("--seed", type=int, required=True)
    plan.add_argument("--rate", type=rate_tenths)
    plan.add_argument("--hold-seconds", type=int, default=300)
    plan.add_argument("--warmup-seconds", type=int, default=60)
    plan.add_argument("--overload", action="store_true")
    plan.add_argument("--ceiling", type=rate_tenths, default=100_000)

    planning_options(plan)
    run_options(action("run", run_campaign, "run or resume a persisted campaign"))

    stock = action("stock", report_stock, "compare hold and overload requirements with seeded stock")
    stock.add_argument("--bundle", type=Path, action="append", default=[])
    stock.add_argument("--rate", type=rate_tenths, action="append", required=True)
    stock.add_argument("--seed", type=int, required=True)
    stock.add_argument("--ceiling", type=rate_tenths, default=100_000)
    stock.add_argument("--output", type=Path)

    mint = action("mint-tokens", mint_tokens, "create a private block file covering one or more plans")
    mint.add_argument("--plan", type=Path, action="append", required=True)
    mint.add_argument("--block-tokens", type=Path, required=True)

    install = action("install-tokens", install_tokens, "install block digests in a restored database")
    install.add_argument("--block-tokens", type=Path, required=True)
    install.add_argument("--container", required=True)
    install.add_argument("--database", default="postgres")
    install.add_argument("--user", default="postgres")

    replay = action("replay", replay_plan, "replay one sealed attempt and record every due slot")
    replay.add_argument("--plan", type=Path, required=True)
    replay.add_argument("--output", type=Path, required=True)
    replay.add_argument("--k6-tools", type=Path, required=True)
    replay.add_argument("--block-tokens", type=Path, required=True)
    replay.add_argument("--url", default="http://127.0.0.1:18080")

    calibration = action("calibrate", measure_calibration, "measure clean generator delivery against a fast fixture")
    calibration.add_argument("--k6-tools", type=Path, required=True)
    calibration.add_argument("--output", type=Path, required=True)
    calibration.add_argument("--seed", type=int, default=72)
    calibration.add_argument("--rate", type=rate_tenths, action="append")
    calibration.add_argument("--seconds", type=int, default=300, choices=range(1, 301), metavar="1–300")
    calibration.add_argument("--repeat", type=int, default=2, choices=range(1, 6))
    calibration.add_argument("--confirm", action="store_true")
    effects = action("reconcile", reconcile_attempt, "check committed effects and conflict pairs after drain")
    effects.add_argument("--plan", type=Path, required=True)
    effects.add_argument("--attempt", type=Path, required=True)
    effects.add_argument("--dataset-manifest", type=Path, required=True)
    effects.add_argument("--output", type=Path, required=True)
    effects.add_argument("--container", required=True)
    effects.add_argument("--database", default="postgres")
    effects.add_argument("--user", default="postgres")
    return bench


def load_catalog(root, path):
    catalog = Catalog(path)
    if catalog.manifest["inputs"]["contractSha256"] != contract_digest(root):
        raise ValueError("dataset input contract pin differs from this checkout")
    return catalog


def plan_command(args):
    if args.entry:
        if args.rate is not None or args.overload or (args.hold_seconds, args.warmup_seconds, args.ceiling) != (
            300, 60, 100_000,
        ):
            raise ValueError("the campaign protocol fixes attempt schedules")
        return plan_campaign(args)
    if args.allocation or args.calibration or args.pilot_lowest is not None or args.rate is None:
        raise ValueError("provide --entry and --calibration for a campaign, or --rate for one attempt")
    return build_plan(args)


def build_plan(args):
    catalog = load_catalog(args.root, args.bundle)
    if args.rate > args.ceiling:
        raise ValueError("planned rate exceeds the generator ceiling")
    attempt = phases(args.rate, args.hold_seconds, args.warmup_seconds, args.overload, args.ceiling)
    planner = Planner(catalog, args.seed)
    planner.plan(attempt)
    manifest = catalog.manifest
    dataset = {"scale": manifest["scale"], "revision": manifest["revision"],
               "manifestSha256": digest_file(args.bundle / "manifest.json")}
    proof = lambda: {"status": "allocated", "independentReservations": [
        {"organisationSize": size, "organisationId": str(org), "membershipId": member, "guard": guard, "legs": count}
        for (size, org, member, guard), count in sorted(planner.usage.items())
    ]}
    result = seal(args.root, args.output, args.seed, dataset, attempt, planner.slots, proof=proof)
    print(encode({"planSha256": result["sha256"], "phases": result["phases"]}), end="")


def report_stock(args):
    catalogs = {}
    for path in args.bundle:
        catalog = load_catalog(args.root, path)
        scale = catalog.manifest["scale"]
        if scale in catalogs:
            raise ValueError(f"multiple bundles specified for {scale}")
        catalogs[scale] = catalog
    report = encode(stock_report(args.seed, args.rate, catalogs, args.ceiling))
    if args.output:
        with args.output.open("x", encoding="utf-8") as target:
            target.write(report)
    else:
        print(report, end="")


def mint_tokens(args):
    users = {user for path in args.plan for user in open_plan(path)["users"]}
    write_block(args.block_tokens, users)
    print(f"Minted private bearer values for {len(users)} users.")


def install_tokens(args):
    db = PostgreSQL(args.container, args.database, args.user)
    db.verify_image(args.root)
    print(f"Installed canonical token rows for {install_block(db, args.block_tokens)} users.")


def replay_plan(args):
    result = run_attempt(args.root, args.plan, args.output, args.k6_tools, args.url, block=args.block_tokens)
    print(encode(result), end="")
    return result["exitCode"] or int(any(
        not verify_caps(phase)
        or phase["counts"]["unobserved"] or phase["counts"]["interrupted"]
        for phase in result["phases"]
    ))


def measure_calibration(args):
    result = calibrate(args.root, args.output, args.k6_tools, args.rate, seed=args.seed, seconds=args.seconds,
                       repeat=args.repeat, confirmed=args.confirm)
    print(encode({key: value for key, value in result.items() if key != "holds"}), end="")
    return int(args.confirm and result["provisional"])


def reconcile_attempt(args):
    db = PostgreSQL(args.container, args.database, args.user)
    db.verify_image(args.root)
    variables = ("ENDPOINT", "REGION", "BUCKET", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY")
    settings = [os.environ.get("WB_S3_" + name) for name in variables]
    if any(settings) and not all(settings):
        raise ValueError("provide all five WB_S3 settings to verify committed and deleted objects")
    store = S3(*settings) if all(settings) else None
    result = reconcile(args.plan, args.attempt, args.dataset_manifest, db, store)
    with args.output.open("x", encoding="utf-8") as destination:
        destination.write(encode(result))
    print(encode(result), end="")
    return int(not result["reconciled"])
