"""Run and retain the qualifying Small suite for an already started entry."""

from contextlib import contextmanager
from datetime import UTC, datetime
import fcntl
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit

from wb.compliance_inputs import bind, digest, official_dataset
from wb.dataset.model import DEFAULT_REVISION, REVISIONS
from wb.postgresql import PostgreSQLObserverUnavailable
from wb.runtime import preparation
from wb.runtime.entry import Entry, read_json, write_json
from wb.runtime.host import InvalidSetup, RuntimeFailure, check_host
from wb.runtime.lifecycle import Lifecycle
from wb.runtime.services import digest_file

DIGEST = re.compile("[0-9a-f]{64}")
ATTEMPT_ID = re.compile("[0-9a-f]{24}")
PASSED_PHASES = dict.fromkeys(("setup", "call", "teardown"), "passed")
FORMAT = 1


def add_commands(commands):
    parser = commands.add_parser("compliance", help="Qualify the running entry against the full Small suite")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Repository checkout")
    parser.add_argument("--state-dir", type=Path, default=Path(os.environ.get(
        "WB_STATE_DIR", Path.home() / ".local/state/web-benchmark",
    )), help="Private runtime state directory")
    parser.add_argument("--official-scale", choices=("enterprise", "growth"), default="enterprise")
    parser.add_argument("--official-revision", type=int, choices=REVISIONS, default=DEFAULT_REVISION)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--retry", metavar="ATTEMPT_ID", help="Replace one documented infrastructure failure")
    action.add_argument("--invalidate", metavar="CONFIGURATION_SHA256", help="Invalidate a pass after a confirmed defect")
    parser.add_argument("--incident", metavar="URL", help="Public record of the defect or corrected infrastructure failure")
    parser.set_defaults(run=command)


@contextmanager
def locked_ledger():
    path = Path.home() / ".local/state/web-benchmark-compliance"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.stat().st_uid != os.geteuid() or path.stat().st_mode & 0o077:
        raise InvalidSetup("qualification ledger must be private and owned by the current user (mode 0700)")
    with (path / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise InvalidSetup("another wb compliance execution is using the qualification ledger") from None
        yield path / f"v{FORMAT}", lock.fileno()


def now():
    return datetime.now(UTC).isoformat()


def check_incident(url):
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc != "github.com" or parts.query or parts.fragment
            or not re.fullmatch(r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/[1-9][0-9]*", parts.path)):
        raise InvalidSetup("provide the HTTPS URL of a GitHub issue documenting the incident")


def result(path, verdict):
    print(f"{verdict}  {path}")
    return 0 if verdict == "qualifying" else 1


def valid_suite(evidence, returncode, active, configuration, provenance):
    expected = {
        "entry": configuration["entry"], "profile": configuration["profile"], "allocation": active["allocation"],
        "attempt": active["id"], "ciWithoutSlice": False, "commit": provenance["commit"],
        "buildKey": provenance["buildKey"], "contract": configuration["contract"],
        "small": {
            "revision": configuration["small"]["revision"], "manifestSha256": configuration["small"]["manifestSha256"],
            "snapshot": provenance["snapshot"]["id"],
        },
    }
    inputs = evidence.get("inputs", {})
    cases = evidence.get("cases")
    return (
        returncode == evidence.get("exitCode") == 0
        and evidence.get("diagnostic") is False and "scope" in evidence and evidence["scope"] is None
        and "smokeShard" not in evidence
        and not evidence.get("collectionFailed")
        and evidence.get("missingCategories") == []
        and evidence.get("schemaCheckBefore") == evidence.get("schemaCheckAfter") == "passed"
        and bool(cases) and all(case["phases"] == PASSED_PHASES and not case.get("outOfScope")
                                and not case.get("xfail") for case in cases)
        and all(inputs.get(key) == value for key, value in expected.items())
        and inputs.get("suite") == {key: value for key, value in configuration["suite"].items()
                                    if key.startswith("compliance/")}
        and inputs.get("coverageMapSha256") == configuration["suite"]["contract/coverage.yaml"]
    )


def observed_test_failure(evidence):
    return evidence.get("collectionFailed", False) or any(
        outcome == "skipped" or case.get("xfail")
        or (outcome == "failed" and phase not in case.get("infrastructurePhases", ()))
        for case in evidence.get("cases", [])
        for phase, outcome in case["phases"].items()
    )


def previous_attempt(directory, retry, incident):
    attempts = sorted(directory.glob("attempts/*/qualification.json"))
    if not attempts:
        if retry:
            raise InvalidSetup("retry requires a retained attempt for this frozen configuration")
        return None
    retained = sorted(((path, read_json(path)) for path in attempts), key=lambda item: item[1]["startedAt"])
    if not retry:
        return next((item for item in retained if item[1]["verdict"] == "qualifying"), retained[-1])
    if len(retained) != 1:
        raise InvalidSetup("this frozen configuration has already used its one infrastructure retry")
    path, prior = retained[0]
    suite_path = path.with_name("suite.json")
    suite = read_json(suite_path) if suite_path.is_file() else {}
    if (
        prior["attempt"] != retry or not incident
        or prior["outcome"] not in ("infrastructure-failure", "incomplete")
        or observed_test_failure(suite)
        or suite.get("exitCode") == 0
    ):
        raise InvalidSetup("retry requires a documented infrastructure failure with no observed case failure")
    return path, prior


def reuse(directory, source, attempt, configuration, provenance, official):
    configuration_digest = digest(configuration)
    if (
        attempt["formatVersion"] != FORMAT or attempt["configurationSha256"] != configuration_digest
        or attempt["configuration"] != configuration
    ):
        raise InvalidSetup("the retained qualification does not match the frozen configuration")
    if digest_file(source.with_name("suite.json")) != attempt["suiteSha256"]:
        raise InvalidSetup("the retained passing suite does not match its evidence checksum")
    if attempt["officialDataset"] == official and attempt["provenance"]["commit"] == provenance["commit"]:
        return result(source, "qualifying")
    selection = {
        "formatVersion": FORMAT, "verdict": "qualifying",
        "configurationSha256": configuration_digest,
        "reviewedInputSha256": configuration["reviewedInputSha256"],
        "smallPass": {
            "attempt": attempt["attempt"], "qualificationSha256": digest_file(source),
            "suiteSha256": attempt["suiteSha256"],
        },
        "commit": provenance["commit"],
        "officialDataset": official, "officialDatasetRequirements": ["verified-snapshot", "pilot-evidence"],
    }
    selections = directory / "selections"
    selections.mkdir(exist_ok=True)
    destination = selections / f"{digest(selection)}.json"
    if not destination.is_file():
        write_json(destination, selection)
    return result(destination, "qualifying")


def execute(directory, runtime, active, configuration, provenance, official, retry, incident, lock_fd):
    attempt = active["id"]
    evidence_dir = directory / "attempts" / attempt
    if (runtime.directory(active) / "compliance-used").exists() or evidence_dir.exists():
        raise InvalidSetup("start a fresh restored attempt before running the compliance suite")
    evidence_dir.mkdir(mode=0o700, parents=True)
    destination = evidence_dir / "qualification.json"
    suite_path = evidence_dir / "suite.json"
    record = {
        "formatVersion": FORMAT,
        "attempt": attempt, "startedAt": now(), "verdict": "non-qualifying", "outcome": "incomplete",
        "configurationSha256": digest(configuration), "configuration": configuration, "provenance": provenance,
        "officialDataset": official, "officialDatasetRequirements": ["verified-snapshot", "pilot-evidence"],
    }
    if retry:
        record["retry"] = {"replaces": retry, "incident": incident}
    write_json(destination, record)

    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("PYTEST_", "PYTHON")) and key != "COVERAGE_PROCESS_START"}
    env.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONTZPATH="")
    root = runtime.root
    argv = [
        sys.executable, "-I", "-m", "pytest", "-q", "-c", str(root / "platform/pyproject.toml"),
        "--confcutdir", str(root / "compliance"),
        "--wb-state-dir", str(runtime.state), "--wb-evidence", str(suite_path), str(root / "compliance"),
    ]
    returncode = None
    try:
        # A start can be followed by manual use before the suite is invoked.
        # Confirm the restored data and the queue baseline again before any case runs.
        entry = Entry(root, root / active["entry"], active["allocation"], runtime.state, runtime.pins)
        snapshot = Path(active["snapshot"])
        services = runtime.service_runtime(active, read_json(snapshot / "credentials.json"))
        preparation.verify_restored_dataset(root, snapshot, read_json(snapshot / "receipt.json"), services, entry)
        runtime.wait_queue(entry, entry.built_images(), services, timeout=0, require_clean=True,
                           slice_name=runtime.slice(active).name)
        returncode = subprocess.run(argv, cwd=root, env=env, pass_fds=(lock_fd,)).returncode
    except (KeyboardInterrupt, OSError, PostgreSQLObserverUnavailable):
        record["outcome"] = "infrastructure-failure"
    except (RuntimeFailure, ValueError, KeyError, TypeError):
        record["outcome"] = "setup-failed"
    finally:
        suite = read_json(suite_path) if suite_path.is_file() else {}
        if returncode is not None:
            record["pytestExitCode"] = returncode
            record["outcome"] = "suite-failed"
            infrastructure = returncode < 0 or returncode in (2, 3) or any(
                case.get("infrastructurePhases") for case in suite.get("cases", [])
            )
            if infrastructure and not observed_test_failure(suite):
                record["outcome"] = "infrastructure-failure"
        if suite:
            record["suiteSha256"] = digest_file(suite_path)
        if valid_suite(suite, returncode, active, configuration, provenance):
            record["outcome"] = "runtime-changed"
            try:
                if read_json(runtime.active) == active:
                    current, after = bind(runtime, active)
                    if current == configuration and after["commit"] == provenance["commit"]:
                        record.update(outcome="passed", verdict="qualifying", placementAfter=after["placement"])
            except (RuntimeFailure, OSError, ValueError, KeyError, TypeError):
                pass
        record["finishedAt"] = now()
        write_json(destination, record)
    return result(destination, record["verdict"])


def command(args):
    try:
        if args.incident:
            check_incident(args.incident)
        if bool(args.incident) != bool(args.retry or args.invalidate):
            raise InvalidSetup("--incident is required with --retry or --invalidate")
        if args.retry and not ATTEMPT_ID.fullmatch(args.retry):
            raise InvalidSetup("expected a retained runtime attempt ID")
        if args.invalidate and not DIGEST.fullmatch(args.invalidate):
            raise InvalidSetup("expected a frozen configuration SHA-256")
        with locked_ledger() as (ledger, lock_fd):
            if args.invalidate:
                directory = ledger / args.invalidate
                prior = previous_attempt(directory, None, None)
                if prior is None or prior[1]["verdict"] != "qualifying":
                    raise InvalidSetup("no retained pass for that frozen configuration")
                destination = directory / "invalidation.json"
                if not destination.is_file():
                    write_json(destination, {"formatVersion": FORMAT, "configurationSha256": args.invalidate,
                                             "attempt": prior[1]["attempt"], "incident": args.incident,
                                             "recordedAt": now(), "verdict": "non-qualifying"})
                result(destination, "non-qualifying")
                return 0

            runtime = Lifecycle(args.root.resolve(), args.state_dir.resolve())
            if not runtime.active.is_file():
                raise InvalidSetup("start an entry from a verified Small snapshot before qualification")
            active = read_json(runtime.active)
            if (active["phase"] != "running" or Path(active["root"]) != runtime.root
                    or not ATTEMPT_ID.fullmatch(active["id"])):
                raise InvalidSetup("qualification requires the running attempt from this checkout")
            if active.get("ciWithoutSlice") or os.environ.get("GITHUB_ACTIONS") == "true":
                raise InvalidSetup("qualification requires the benchmark host placement")
            check_host()
            configuration, provenance = bind(runtime, active)
            official = official_dataset(runtime.root, args.official_scale, args.official_revision)
            directory = ledger / digest(configuration)
            invalidation = directory / "invalidation.json"
            if invalidation.is_file():
                return result(invalidation, "non-qualifying")
            retained = previous_attempt(directory, args.retry, args.incident)
            if retained and not args.retry:
                source, attempt = retained
                if attempt["verdict"] == "qualifying":
                    return reuse(directory, source, attempt, configuration, provenance, official)
                return result(source, "non-qualifying")
            return execute(directory, runtime, active, configuration, provenance, official,
                           args.retry, args.incident, lock_fd)
    except (RuntimeFailure, OSError, ValueError, KeyError, TypeError) as error:
        print(f"wb compliance: {error}", file=sys.stderr)
        return 1
