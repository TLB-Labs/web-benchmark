"""Collect deployment context through the normal entry build and runtime lifecycle."""

from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import re
from shutil import copyfileobj
import socket
from subprocess import DEVNULL, Popen, TimeoutExpired
from tempfile import TemporaryDirectory
from threading import Timer
from time import monotonic_ns, sleep
import tomllib
from urllib.request import urlopen

from wb.compliance_inputs import committed_checkout, digest
from wb.dataset.model import DEFAULT_REVISION
from wb.dataset.probe import issue_bearer
from wb.dataset.storage import read_manifest
from wb.deployment.builds import BUILDER_CPUS, cold_builds, image_inventory, save_image
from wb.deployment.dependencies import dependency_inventory
from wb.deployment.evidence import DEADLINE_NS, PROBE_NS, REQUEST_NS, validate_deployment
from wb.runtime import preparation, snapshots
from wb.runtime.cgroups import require_whole_cores
from wb.runtime.entry import PROFILE, encode, read_json, write_json
from wb.runtime.host import HOST, InvalidSetup, check_host, check_ports, inspect, run
from wb.runtime.services import digest_file, image_reference, stage_image

MIXED_TEST = re.compile(rb"#\s*\[\s*(?:cfg\(test\)|test\s*\]|(?:tokio|actix_web)::test)")


def stage_cloc(state, pin):
    target = state / "bin" / "cloc.pl"
    target.parent.mkdir(exist_ok=True)
    if not target.is_file() or digest_file(target) != pin["sha256"]:
        with TemporaryDirectory(dir=target.parent, prefix="cloc-") as directory:
            candidate = Path(directory) / "cloc.pl"
            with urlopen(pin["url"], timeout=60) as source, candidate.open("wb") as output:
                copyfileobj(source, output)
            if digest_file(candidate) != pin["sha256"]:
                raise InvalidSetup("cloc does not match the locked SHA-256")
            candidate.replace(target)
    if run("perl", target, "--version").stdout.decode().strip() != pin["version"]:
        raise InvalidSetup("staged cloc reports the wrong version")
    return target


def line_inventory(entry, cloc, pin, directory):
    inputs = entry.data["sourceFiles"]
    tracked = set(run("git", "-C", entry.root, "ls-files", "-z").stdout.decode().split("\0"))
    build = entry.data["build"]
    exclude = {*build["dependencyManifests"], *build["dependencyLocks"], build["toolchainLock"],
               build["artifactLock"], entry.relative}
    configuration = set(inputs["configuration"])
    source = set(inputs["maintained"]) | set(inputs["migrations"])
    for path in inputs["shared"]:
        if Path(path).name in (".dockerignore", "Caddyfile") or "/config/" in path:
            configuration.add(path)
        else:
            source.add(path)
    paths = sorted((source | configuration) - exclude)
    paths = [path for path in paths if path.startswith(f"implementations/{entry.data['implementation']}/")
             and Path(path).name != ".gitignore"]
    if not set(paths) <= tracked:
        raise InvalidSetup("cloc input list contains untracked files")
    base = ("perl", cloc, "--by-file", "--skip-uniqueness", "--json", "--force-lang=INI,conf")
    groups = (
        ([entry.repo_path(path) for path in paths if Path(path).name not in (".dockerignore", "Caddyfile")], ()),
        ([entry.repo_path(path) for path in paths if Path(path).name in (".dockerignore", "Caddyfile")],
         ("--force-lang=Bourne Shell",)),
    )
    counts = {}
    for files, flags in groups:
        if not files:
            continue
        listing = directory / "cloc-list"
        listing.write_text("".join(f"{path}\n" for path in files))
        data = json.loads(run(*base, *flags, f"--list-file={listing}", timeout=120).stdout)
        counts.update({Path(path).relative_to(entry.root).as_posix(): row for path, row in data.items()
                       if path not in ("header", "SUM")})
    records = []
    for relative in paths:
        path = entry.root / relative
        if path.is_symlink():
            raise InvalidSetup("cloc input is a symlink")
        content = path.read_bytes()
        row = counts.get(relative)
        if row is None:
            if content.strip():
                raise InvalidSetup(f"cloc did not count {relative}")
            row = {"code": 0, "language": "Empty", "blank": len(content.splitlines()), "comment": 0}
        else:
            row = {key: row[key] for key in ("code", "language", "blank", "comment")}
        if path.name in (".dockerignore", "Caddyfile"):
            row["language"] = path.name
        records.append(row | {
            "path": relative, "sha256": digest_file(path), "category": "configuration" if relative in configuration else "source",
            "shared": relative in inputs["shared"], "mixedProductionTest": bool(MIXED_TEST.search(content)),
        })
    return {"version": pin["version"], "sha256": pin["sha256"], "files": records}


def interrupt_probe(connection):
    try:
        connection.shutdown(socket.SHUT_RDWR)
    except OSError:
        # The response may have completed as the timer fired.
        pass


def probe(path, bearer, expected, deadline):
    try:
        with socket.create_connection((HOST, 18080), max(0, deadline - monotonic_ns()) / 1e9) as connection:
            timer = Timer(max(0, deadline - monotonic_ns()) / 1e9, interrupt_probe, (connection,))
            timer.start()
            try:
                http = HTTPConnection(HOST, 18080)
                http.sock = connection
                http.request("GET", path, headers={"Authorization": f"Bearer {bearer}"})
                with http.getresponse() as response:
                    if response.status == 200 and response.headers.get_content_type() == "application/json":
                        body = response.read()
                        finished = monotonic_ns()
                        if finished <= deadline and encode(json.loads(body)) == expected:
                            return "correct", finished
            finally:
                timer.cancel()
                timer.join()
    except (OSError, ValueError, HTTPException):
        pass
    return "unready", monotonic_ns()


def timed_start(names, path, bearer, expected):
    probes = []
    expected = encode(expected)
    started = monotonic_ns()
    with Popen(("docker", "start", *names), stdout=DEVNULL, stderr=DEVNULL) as process:
        deadline = started + DEADLINE_NS
        tick = started
        while (now := monotonic_ns()) < deadline:
            if now < tick:
                sleep((tick - now) / 1e9)
                continue
            if (process.poll() or 0) != 0:
                break
            outcome, finished = probe(path, bearer, expected, min(now + REQUEST_NS, deadline))
            probes.append({"startNS": now - started, "finishNS": finished - started, "outcome": outcome})
            if outcome == "correct" and finished <= deadline:
                break
            tick = now + PROBE_NS
        try:
            status = process.wait(timeout=5)
        except TimeoutExpired:
            process.kill()
            status = process.wait()
    correct = probes and probes[-1]["outcome"] == "correct" and probes[-1]["finishNS"] <= DEADLINE_NS
    crashed = status != 0 or any(not (inspect(name) or {}).get("Running") for name in names)
    if correct and not crashed:
        return {"outcome": "success", "elapsedNS": probes[-1]["finishNS"], "probes": probes}
    return {"outcome": "crash" if crashed else "timeout", "elapsedNS": None, "probes": probes}


def cold_start(runtime, entry, build, snapshot, receipt, manifest):
    record = runtime.restore(entry, snapshot, receipt)
    try:
        services = runtime.service_runtime(record, read_json(snapshot / "credentials.json"))
        record["phase"] = "starting"
        write_json(runtime.active, record)
        runtime.slice(record).start()
        services.start()
        snapshots.apply_delta(runtime, entry, build, services, snapshot, receipt)
        preparation.verify_restored_dataset(runtime.root, snapshot, receipt, services, entry)
        runtime.wait_queue(entry, build, services, timeout=0, require_clean=True)
        bearer = issue_bearer(services.database(), manifest)
        fixture = manifest["coldStartProbe"]
        runtime.start_entry(entry, build, services, record, create_only=True)
        names = (record["web"], *record["workers"], record["ingress"])
        result = timed_start(names, fixture["path"], bearer, fixture["expectedResponse"])
        if result["outcome"] == "success":
            runtime.check_resources(record, "after-cold-start")
        return result
    finally:
        runtime.finish(record)


def collect(runtime, entry, output, *, builds, starts, revision=DEFAULT_REVISION):
    if output.exists():
        raise InvalidSetup("deployment output already exists")
    check_host()
    check_ports()
    require_whole_cores(BUILDER_CPUS)
    if runtime.active.exists():
        raise InvalidSetup("stop the active runtime before collecting deployment evidence")
    commit = committed_checkout(entry.root)
    pins = tomllib.loads((entry.root / "platform/deployment-tools.lock.toml").read_text())
    if (pins["lockVersion"], pins["platform"]) != (1, "linux/amd64"):
        raise InvalidSetup("unsupported deployment tools lock")
    key = entry.build_key()
    cloc = stage_cloc(runtime.state, pins["cloc"])
    stage_image(image_reference(pins["buildkit"]))
    service_roles = ("nginx", "postgresql", "rustfs") + (("redis",) if entry.redis else ())
    for role in service_roles:
        stage_image(image_reference(runtime.pins[role]))
    created = datetime.now(UTC).isoformat()
    with TemporaryDirectory(dir=runtime.state, prefix="deployment-") as temporary:
        directory = Path(temporary)
        lines = line_inventory(entry, cloc, pins["cloc"], directory)
        build_runs = cold_builds(entry, key, builds, pins["buildkit"])
        dependencies = dependency_inventory(entry, directory)
        images, start_runs, dataset = {}, [], None
        if entry.build_path.exists() and read_json(entry.build_path)["key"] == key:
            build = entry.built_images(key)
            images = {name: image_inventory(entry.directory / row["archive"], row["image"])
                      for name, row in build["images"].items()}
            nginx = runtime.pins["nginx"]
            archive = directory / "nginx.tar"
            save_image(image_reference(nginx), archive)
            images["nginx"] = image_inventory(archive, nginx["digest"])
            snapshot, receipt = runtime.prepare(entry, scale="small", revision=revision, build=build, verify=False)
            manifest = read_manifest(runtime.root, snapshot / "dataset-manifest.json")
            dataset = {name: receipt["dataset"][name] for name in ("scale", "revision", "manifestSha256")}
            dataset["probeSha256"] = digest(manifest["coldStartProbe"])
            for number in range(1, starts + 1):
                start_runs.append(cold_start(runtime, entry, build, snapshot, receipt, manifest))
                print(f"Cold start {number}/{starts}: {start_runs[-1]['outcome']}.")
    record = {
        "formatVersion": 1, "entry": entry.id, "commit": commit, "profile": PROFILE, "allocation": "baseline",
        "entryManifestSha256": digest_file(entry.path), "buildKey": key, "startedAt": created,
        "buildkitDigest": pins["buildkit"]["digest"], "builderCPUs": BUILDER_CPUS,
        "buildRepeats": builds, "startRepeats": starts, "dataset": dataset,
        "probePeriodNS": PROBE_NS, "requestTimeoutNS": REQUEST_NS, "startDeadlineNS": DEADLINE_NS,
        "linesOfCode": lines, "dependencies": dependencies, "images": images, "builds": build_runs, "starts": start_runs,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    write_json(output, validate_deployment(record))
    return record
