from contextlib import contextmanager, nullcontext
import gzip
import json
import os
from pathlib import Path
from shutil import copyfileobj
import socket
import stat
import sys
from tempfile import TemporaryFile
import time
import tomllib
from urllib.error import URLError

from wb.dataset.model import DEFAULT_REVISION, REVISIONS, SCALES
from wb.runtime import preparation, snapshots
from wb.runtime.cgroups import ALLOCATIONS, AttemptSlice, CiPlacement, ContainerExited, cpu_set
from wb.runtime.entry import Entry, WORKER_READY, read_json, write_ingress, write_json
from wb.runtime.host import (
    HOST, InvalidSetup, RuntimeFailure, check_host, check_ports, docker, inspect, mount,
    remove_containers, start_container, stop_containers, wait_for,
)
from wb.runtime.services import LOCAL_HTTP, Services, digest_file, image_reference, provision

APP_PHASES = {"starting", "running"}
TRANSITION_SOCKET = "\0web-benchmark-runtime"


class TransitionLockUnavailable(RuntimeFailure):
    """The operation could not acquire the host-wide runtime lock."""


class UnpreparedSnapshot(RuntimeFailure):
    """The selected entry has no prepared snapshot for this dataset."""


def nginx_argv(allocation):
    workers = len(cpu_set(ALLOCATIONS[allocation][0])) // 2
    return ("/usr/sbin/nginx", "-c", "/etc/wb-nginx/nginx.conf", "-g", f"daemon off; worker_processes {workers};")


@contextmanager
def transition_lock(wait=0.0):
    # The abstract socket is host-wide even when operators choose different state directories.
    deadline = time.monotonic() + wait
    with socket.socket(socket.AF_UNIX) as lock:
        while True:
            try:
                lock.bind(TRANSITION_SOCKET)
                break
            except OSError as error:
                if time.monotonic() >= deadline:
                    raise TransitionLockUnavailable("another wb runtime transition holds the host lock") from error
                time.sleep(0.2)
        yield


def add_commands(commands):
    common = {
        "provision": "Stage pinned runtime tools and verify host setup",
        "build": "Build and export an entry's OCI images",
        "prepare": "Prepare and snapshot the supporting services",
        "start": "Start an attempt from a prepared snapshot",
        "stop": "Drain and stop the active attempt",
        "reset": "Restore a prepared snapshot to offline service volumes",
    }
    for action, help_text in common.items():
        parser = commands.add_parser(action, help=help_text)
        parser.add_argument("--root", default=Path.cwd(), type=Path, help="Repository checkout")
        parser.add_argument(
            "--state-dir", type=Path,
            default=Path(os.environ.get("WB_STATE_DIR", Path.home() / ".local/state/web-benchmark")),
            help="Private runtime state directory outside the checkout",
        )
        if action in {"build", "prepare", "start", "reset"}:
            parser.add_argument("entry", type=Path, help="Entry manifest path relative to the checkout")
            parser.add_argument("--allocation", choices=ALLOCATIONS, default="baseline")
        if action == "provision":
            parser.add_argument("--stage-only", action="store_true", help="Stage pins without the privileged slice probe")
        if action in {"prepare", "start", "reset"}:
            dataset = parser.add_mutually_exclusive_group()
            dataset.add_argument("--scale", choices=SCALES, default="small", help="Dataset scale (default: small)")
            parser.add_argument("--revision", type=int, choices=REVISIONS, default=DEFAULT_REVISION,
                                help=f"Dataset revision (default: {DEFAULT_REVISION})")
            dataset.add_argument("--smoke", action="store_true", help="Use a fixture with an empty dataset")
        if action in {"prepare", "start"}:
            parser.add_argument("--ci-no-slice", action="store_true", help="Skip benchmark CPU placement on GitHub-hosted CI")
        if action == "build":
            parser.add_argument("--ci-cache", action="store_true", help="Use the hosted BuildKit layer cache")
        if action == "stop":
            parser.add_argument("--skip-drain", action="store_true", help="Tear down an interrupted attempt immediately")
        parser.set_defaults(run=runtime_command, action=action)


def runtime_command(args):
    try:
        # A build only writes this state directory and content-addressed images, so it never blocks
        # another checkout's transitions, such as worker control during a compliance run.
        with nullcontext() if args.action == "build" else transition_lock():
            ci_without_slice = getattr(args, "ci_no_slice", False)
            if ci_without_slice and os.environ.get("GITHUB_ACTIONS") != "true":
                raise InvalidSetup("--ci-no-slice is only available in GitHub Actions")
            runtime = Lifecycle(args.root.resolve(), args.state_dir.resolve(), ci_without_slice=ci_without_slice)
            if args.action == "provision":
                if runtime.active.exists():
                    raise RuntimeFailure("stop the active runtime before provisioning")
                provision(runtime.root, runtime.state, runtime.pins, os.urandom(12).hex(), not args.stage_only)
            elif args.action == "stop":
                runtime.stop(drain=not args.skip_drain)
            else:
                entry = Entry(runtime.root, runtime.root / args.entry, args.allocation, runtime.state, runtime.pins)
                match args.action:
                    case "build":
                        if runtime.active.exists():
                            raise RuntimeFailure("stop the active runtime before building")
                        if args.ci_cache and os.environ.get("GITHUB_ACTIONS") != "true":
                            raise InvalidSetup("--ci-cache is only available in GitHub Actions")
                        entry.build(ci_cache=args.ci_cache)
                        print(f"Built {entry.id}.")
                    case "prepare":
                        runtime.prepare(entry, scale=args.scale, revision=args.revision, smoke=args.smoke)
                    case "start":
                        runtime.start(entry, scale=args.scale, revision=args.revision, smoke=args.smoke)
                    case "reset":
                        runtime.reset(entry, scale=args.scale, revision=args.revision, smoke=args.smoke)
    except (RuntimeFailure, OSError, ValueError, KeyError) as error:
        print(f"wb {args.action}: {error}", file=sys.stderr)
        return 1
    return 0


class Lifecycle:
    def __init__(self, root, state, *, ci_without_slice=False):
        self.root = root
        self.state = state
        self.ci_without_slice = ci_without_slice
        if state.is_relative_to(root):
            raise RuntimeFailure("runtime state belongs outside the repository checkout")
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = state.stat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise RuntimeFailure("runtime state directory must be private and owned by the current user (mode 0700)")
        lock = tomllib.loads((root / "platform/services.lock.toml").read_text())
        if lock.pop("lockVersion") != 1 or lock.pop("platform") != "linux/amd64":
            raise InvalidSetup("unsupported services lock")
        self.pins = lock
        self.active = state / "active.json"

    def record(self, entry, phase, snapshot=None, *, owner=None, redis=None):
        owner = owner or os.urandom(12).hex()
        record = {
            "id": owner, "phase": phase, "root": str(self.root),
            "redis": bool(entry and entry.redis) if redis is None else redis,
            "ciWithoutSlice": self.ci_without_slice,
            "snapshot": str(snapshot) if snapshot else None,
        }
        if entry is not None:
            record.update({
                "entry": entry.relative, "allocation": entry.allocation,
                "ingress": f"wb-{owner}-nginx", "web": f"wb-{owner}-web",
                "web_signal": entry.web["stopSignal"],
                "workers": [
                    f"wb-{owner}-worker-{worker}-{index + 1}"
                    for worker in entry.workers
                    for index in range(entry.resources["workerReplicas"][worker])
                ],
            })
            if entry.tuning_values is not None:
                record["tuningValues"] = entry.tuning_values
            elif entry.receipt:
                record["frozen"] = entry.freeze_reference()
        self.directory(record).mkdir(parents=True)
        write_json(self.active, record)
        return record

    def directory(self, record):
        return self.state / "attempts" / record["id"]

    def service_runtime(self, record, keys=None):
        return Services(
            record["id"], self.directory(record), self.pins, record["redis"], keys,
            ci_without_slice=record.get("ciWithoutSlice", False),
        )

    def slice(self, record):
        if record.get("ciWithoutSlice", False):
            return CiPlacement()
        return AttemptSlice(f"wb{record['id']}.slice", record["allocation"])

    def prepared(self, entry, build, scale, revision, *, smoke=False, expected=None):
        directory = snapshots.shared_directory(self, scale, revision, smoke)
        canonical = directory / "canonical"
        if canonical.is_dir():
            dataset = snapshots.shared_dataset(canonical, scale, revision, smoke, expected)
            key = snapshots.shared_entry_key(self, entry, build, dataset)
            snapshot = directory / key
            if snapshot.is_dir():
                receipt = read_json(snapshot / "receipt.json")
                if (receipt["key"] != key or receipt["smoke"] != smoke
                        or set(receipt["archives"]) != ({"redis"} if entry.redis else set())
                        or not {"bookkeepingSha256", "deltaSha256", "canonicalSnapshotId",
                                "canonicalReceiptSha256"} <= receipt.keys()):
                    raise InvalidSetup("snapshot inputs differ from the requested entry or dataset")
                return snapshot, receipt
        selection = "--smoke" if smoke else f"--scale {scale} --revision {revision}"
        raise UnpreparedSnapshot(f"run wb prepare for {entry.id}/{entry.allocation} with {selection} first")

    def prepare(self, entry, *, scale="small", revision=DEFAULT_REVISION, smoke=False,
                bundle=None, expected=None, build=None, verify=True):
        if self.active.exists():
            raise RuntimeFailure("stop the active runtime before preparing")
        check_host(ci_without_slice=self.ci_without_slice)
        if build is None:
            build = entry.built_images()
        if bundle is not None:
            manifest_sha = digest_file(bundle / "manifest.json")
            if expected is not None and manifest_sha != expected:
                raise InvalidSetup("snapshot bundle differs from the requested dataset")
            expected = manifest_sha
        options = {"scale": scale, "revision": revision, "smoke": smoke}
        canonical, dataset = snapshots.ensure_canonical(self, bundle=bundle, expected=expected, **options)
        target = canonical.parent / snapshots.shared_entry_key(self, entry, build, dataset)
        reused = target.is_dir()
        if not reused:
            check_ports()
            snapshots.publish_shared(self, entry, build, target, canonical=canonical, key=target.name, **options)
        snapshot, receipt = self.prepared(entry, build, scale, revision, smoke=smoke, expected=expected)
        if verify:
            self.verify_snapshot(snapshot, receipt)
        if not reused or verify:
            print(f"{'Reused' if reused else 'Prepared'} shared snapshot for {entry.id}/{entry.allocation}.")
        return snapshot, receipt

    @staticmethod
    def verify_snapshot(path, receipt):
        archives = Lifecycle.snapshot_archives(path, receipt)
        for service, (archive, expected) in archives.items():
            if digest_file(archive) != expected:
                raise InvalidSetup(f"snapshot checksum mismatch for {service}")
        return {service: archive for service, (archive, _) in archives.items()}

    @staticmethod
    def snapshot_archives(path, receipt):
        archives = {service: (path / f"{service}.tar", expected)
                    for service, expected in receipt["archives"].items()}
        if ("credentialsSha256" in receipt
                and digest_file(path / "credentials.json") != receipt["credentialsSha256"]):
            raise InvalidSetup("snapshot credentials checksum mismatch")
        dataset = receipt.get("dataset")
        if dataset and digest_file(path / "dataset-manifest.json") != dataset["manifestSha256"]:
            raise InvalidSetup("snapshot dataset manifest checksum mismatch")
        if "deltaSha256" in receipt:
            if digest_file(path / snapshots.POSTGRES_DELTA) != receipt["deltaSha256"]:
                raise InvalidSetup("snapshot PostgreSQL delta checksum mismatch")
            canonical = path.parent / "canonical"
            canonical_receipt_path = canonical / "receipt.json"
            if digest_file(canonical_receipt_path) != receipt["canonicalReceiptSha256"]:
                raise InvalidSetup("canonical snapshot receipt checksum mismatch")
            base = read_json(canonical_receipt_path)
            if (base["snapshotId"] != receipt["canonicalSnapshotId"]
                    or set(base["archives"]) != {"postgresql", "rustfs"}
                    or "deltaSha256" in base
                    or base["smoke"] != receipt["smoke"]
                    or (base["dataset"] or {}).get("manifestSha256") != (dataset or {}).get("manifestSha256")):
                raise InvalidSetup("canonical snapshot differs from the delta's source")
            archives.update(Lifecycle.snapshot_archives(canonical, base))
        return archives

    def restore(self, entry, snapshot, receipt, *, owner=None):
        started = time.monotonic()
        archives = self.snapshot_archives(snapshot, receipt)
        verify_seconds = time.monotonic() - started
        check_ports()
        record = self.record(entry, "restoring", snapshot, owner=owner)
        services = self.service_runtime(record)
        try:
            services.create_volumes()
            free_before = services.volume_free_bytes()
            copy_times = {}
            archive_bytes = {}
            for service in services.names:
                archive, expected = archives[service]
                stage = time.monotonic()
                services.restore_archive(service, archive, expected)
                copy_times[service] = time.monotonic() - stage
                archive_bytes[service] = archive.stat().st_size
            record["restore"] = {
                "snapshotId": receipt.get("snapshotId", snapshot.name),
                "receiptSha256": digest_file(snapshot / "receipt.json"),
                # Archive hashing is included in copyAndSyncSeconds.
                "metadataVerificationSeconds": verify_seconds, "archiveBytes": archive_bytes,
                "copyAndSyncSeconds": copy_times, "freeBytesBefore": free_before,
                "freeBytesAfter": services.volume_free_bytes(),
                "offlineRestoreSeconds": time.monotonic() - started,
            }
            write_json(self.directory(record) / "restore.json", record["restore"])
            record["phase"] = "restored"
            write_json(self.active, record)
        except BaseException:
            self.cleanup(record)
            raise
        return record

    def reset(self, entry, *, scale="small", revision=DEFAULT_REVISION, smoke=False):
        check_host()
        build = entry.built_images()
        try:
            snapshot, receipt = self.prepared(entry, build, scale, revision, smoke=smoke)
        except UnpreparedSnapshot as error:
            if smoke or scale != "small":
                raise
            # Existing smoke callers can reset their fixture without a dataset selection.
            try:
                snapshot, receipt = self.prepared(entry, build, scale, revision, smoke=True)
            except UnpreparedSnapshot:
                raise error from None
        if self.active.exists():
            current = read_json(self.active)
            if (current["phase"] == "restored" and current["snapshot"] == str(snapshot)
                    and current["root"] == str(self.root)
                    and current["entry"] == entry.relative and current["allocation"] == entry.allocation
                    and current.get("restore", {}).get("receiptSha256") == digest_file(snapshot / "receipt.json")):
                self.verify_snapshot(snapshot, receipt)
                print(f"{entry.id}/{entry.allocation} is already restored offline.")
                return
            self.stop(drain=False)
        self.restore(entry, snapshot, receipt)
        print(f"Restored {entry.id}/{entry.allocation} offline.")

    def check_resources(self, record, label):
        names = (record["ingress"], record["web"], *record["workers"])
        try:
            evidence = self.slice(record).verify(names)
        except ContainerExited as error:
            if label == "before-warmup":
                raise InvalidSetup(str(error)) from error
            raise
        write_json(self.directory(record) / f"cgroups-{label}.json", evidence)

    def start(self, entry, *, scale="small", revision=DEFAULT_REVISION, smoke=False, owner=None,
              campaign_snapshot=None, build=None):
        check_host(ci_without_slice=self.ci_without_slice)
        if build is None:
            build = entry.built_images()
        if campaign_snapshot is None:
            snapshot, receipt = self.prepared(entry, build, scale, revision, smoke=smoke)
        else:
            snapshot, dataset = campaign_snapshot
            receipt = self.campaign_receipt(entry, build, snapshot, dataset)
        if smoke != receipt["smoke"]:
            raise InvalidSetup("use wb start --smoke with a smoke snapshot, and ordinary start with a complete snapshot")
        keys = read_json(snapshot / "credentials.json")
        if self.active.exists():
            if owner is not None:
                raise RuntimeFailure("campaign startup requires a fresh runtime")
            record = read_json(self.active)
            if record.get("ciWithoutSlice", False) != self.ci_without_slice:
                raise InvalidSetup("stop the active runtime before changing CI placement")
            if (record["snapshot"] != str(snapshot) or record["root"] != str(self.root)
                    or record["entry"] != entry.relative or record["allocation"] != entry.allocation):
                raise RuntimeFailure("stop the other active runtime first")
            if "tuningValues" in record or record.get("frozen") != (entry.freeze_reference() if entry.receipt else None):
                raise InvalidSetup("stop the active runtime before changing its tuning configuration")
            if record["phase"] == "running":
                self.slice(record).verify((record["ingress"], record["web"], *record["workers"]))
                print(f"Attempt {record['id']} is already running.")
                return
            if record["phase"] != "restored":
                raise RuntimeFailure("stop the interrupted runtime before starting again")
            if record.get("restore", {}).get("receiptSha256") == digest_file(snapshot / "receipt.json"):
                self.verify_snapshot(snapshot, receipt)
                check_ports()
            else:
                self.cleanup(record)
                record = self.restore(entry, snapshot, receipt, owner=owner)
        else:
            record = self.restore(entry, snapshot, receipt, owner=owner)
        services = self.service_runtime(record, keys)
        attempt_slice = self.slice(record)
        if campaign_snapshot is not None:
            record["campaignSnapshot"] = True
        record["phase"] = "starting"
        write_json(self.active, record)
        try:
            started = time.monotonic()
            attempt_slice.start()
            services.start()
            service_ready = time.monotonic()
            if "deltaSha256" in receipt:
                snapshots.apply_delta(self, entry, build, services, snapshot, receipt)
            delta_applied = time.monotonic()
            preparation.verify_restored_dataset(self.root, snapshot, receipt, services, entry)
            verified = time.monotonic()
            self.start_entry(entry, build, services, record)
            self.wait_queue(entry, build, services, timeout=0, require_clean=True, slice_name=attempt_slice.name)
            self.check_resources(record, "before-warmup")
            ready = time.monotonic()
            restore = record["restore"]
            restore.update({
                "serviceStartupSeconds": service_ready - started,
                "restoredDatasetChecksSeconds": verified - delta_applied,
                "entryReadinessSeconds": ready - verified,
                "restoreToReadySeconds": restore["offlineRestoreSeconds"] + ready - started,
            })
            if "deltaSha256" in receipt:
                restore["deltaApplySeconds"] = delta_applied - service_ready
            write_json(self.directory(record) / "restore.json", restore)
            record["buildKey"] = build["key"]
            record["phase"] = "running"
            write_json(self.active, record)
        except BaseException as error:
            try:
                self.finish(record, error=error)
            except RuntimeFailure as cleanup_error:
                print(f"wb start cleanup: {cleanup_error}", file=sys.stderr)
            raise
        print(f"Attempt {record['id']} is ready at http://{HOST}:18080.")

    @staticmethod
    def campaign_receipt(entry, build, snapshot, dataset):
        receipt = read_json(snapshot / "receipt.json")
        if (receipt["key"] != snapshots.campaign_key(entry, build, dataset) or receipt["smoke"]
                or receipt["dataset"]["manifestSha256"] != dataset["manifestSha256"]
                or set(receipt["archives"]) != ({"redis"} if entry.redis else set())
                or not {"deltaSha256", "canonicalSnapshotId", "canonicalReceiptSha256"} <= receipt.keys()):
            raise InvalidSetup("campaign snapshot inputs differ from the planned entry or dataset")
        return receipt

    def start_entry(self, entry, build, services, record, *, create_only=False):
        directory = self.directory(record)
        slice_name = self.slice(record).name
        options = ("--cgroup-parent", slice_name) if slice_name else ()
        env = entry.environment("web", services.bindings())
        start_container(
            record["web"], build["images"][entry.web["image"]]["image"], entry.web["argv"][1:],
            options=(*options, "--entrypoint", entry.web["argv"][0]), env=env, owner=record["id"],
            create_only=create_only,
        )
        markers = self.start_workers(entry, build, services.bindings(), record, create_only=create_only)
        config = directory / "nginx"
        write_ingress(entry.protocol, config)
        executable, *argv = nginx_argv(entry.allocation)
        start_container(
            record["ingress"], image_reference(self.pins["nginx"]), argv,
            options=(*options, "--entrypoint", executable, "--user", "101:101",
                     "--mount", mount(config, "/etc/wb-nginx", readonly=True)), owner=record["id"],
            create_only=create_only,
        )

        if create_only:
            return

        def ready():
            for name in (record["web"], record["ingress"], *markers):
                state = inspect(name)
                if not state or not state["Running"]:
                    raise InvalidSetup(f"{name} exited before readiness")
            return all(self.marker_exists(marker) for marker in markers.values()) and all(
                self.probe(path) for path in (entry.data["health"]["live"]["path"], entry.data["health"]["ready"]["path"])
            )

        wait_for("nginx health probes and all worker ready files", ready)

    def start_workers(self, entry, build, bindings, record, *, create_only=False):
        directory = self.directory(record)
        slice_name = self.slice(record).name
        options = ("--cgroup-parent", slice_name) if slice_name else ()
        markers = {}
        workers = (
            (name, worker) for name, worker in entry.workers.items()
            for _ in range(entry.resources["workerReplicas"][name])
        )
        for name, (worker_name, worker) in zip(record["workers"], workers, strict=True):
            ready_dir = directory / name
            ready_dir.mkdir(exist_ok=True)
            ready_dir.chmod(0o1777)
            marker = markers[name] = ready_dir / "ready"
            marker.unlink(missing_ok=True)
            env = entry.environment("workers", bindings, worker_name)
            start_container(
                name, build["images"][worker["image"]]["image"], worker["argv"][1:],
                options=(*options, "--entrypoint", worker["argv"][0],
                         "--mount", mount(ready_dir, str(Path(WORKER_READY).parent))),
                env=env, owner=record["id"], create_only=create_only,
            )
        return markers

    @staticmethod
    def marker_exists(path):
        try:
            return stat.S_ISREG(path.lstat().st_mode)
        except FileNotFoundError:
            return False

    @staticmethod
    def probe(path):
        try:
            with LOCAL_HTTP.open(f"http://{HOST}:18080{path}", timeout=1) as response:
                return response.status == 204
        except (URLError, TimeoutError):
            return False

    def entry_command(self, entry, build, services, role, *, admin=False, slice_name=None, cpus=None, timeout=60):
        command = entry.data["bookkeeping"]["command"] if admin else entry.data["queue"]["inspect"]
        env = entry.environment(role, services.bindings(), admin_url=services.database_url(True) if admin else None)
        bindings = [item for key in env for item in ("--env", key)]
        options = ("--cgroup-parent", slice_name) if slice_name else ()
        if cpus:
            options += ("--cpuset-cpus", cpus)
        return docker(
            "run", "--rm", "--init", "--network=host", "--pull=never",
            "--label", f"wb.runtime={services.owner}", "--entrypoint", command["argv"][0],
            *options, *bindings, build["images"][command["image"]]["image"], *command["argv"][1:],
            env=env, timeout=timeout,
        ).stdout

    def wait_queue(self, entry, build, services, *, timeout, require_clean=False, slice_name=None):
        if entry.data["queue"] is None:
            return
        deadline = time.monotonic() + timeout
        while True:
            data = self.entry_command(
                entry, build, services, "queueInspect", slice_name=slice_name,
                timeout=min(15, max(1, deadline - time.monotonic())) if timeout else 15,
            )
            if queue_empty(data, entry.data["queue"]["names"], require_clean):
                return
            if time.monotonic() >= deadline:
                if require_clean:
                    raise InvalidSetup("the queue baseline is not empty")
                raise RuntimeFailure("the queue did not drain")
            time.sleep(0.25)

    def stop(self, *, drain=True):
        if not self.active.exists():
            print("No active runtime.")
            return
        record = read_json(self.active)
        error = None
        if record["phase"] == "running":
            try:
                if drain:
                    root = Path(record["root"])
                    entry = Entry(root, root / record["entry"], record["allocation"], self.state, self.pins)
                    if "tuningValues" in record:
                        entry = entry.with_tuning_values(record["tuningValues"])
                    keys = read_json(Path(record["snapshot"]) / "credentials.json")
                    services = self.service_runtime(record, keys)
                    self.wait_queue(entry, entry.built_images(), services, timeout=120, slice_name=self.slice(record).name)
            except (RuntimeFailure, ValueError, KeyError, OSError) as failure:
                error = failure
            try:
                self.check_resources(record, "after-drain" if drain else "before-teardown")
            except RuntimeFailure as failure:
                error = failure
        self.finish(record, error=error)
        if error is not None:
            raise error
        print(f"Stopped runtime {record['id']}.")

    def finish(self, record, *, error=None):
        directory = self.directory(record)
        exits = {}
        try:
            if record["phase"] in APP_PHASES:
                exits.update(stop_containers({record["ingress"]: "SIGQUIT"}))
                exits.update(stop_containers({
                    record["web"]: record["web_signal"], **{name: "SIGTERM" for name in record["workers"]},
                }))
            exits.update(self.service_runtime(record).stop())
            for name in exits:
                if record.get("campaignSnapshot"):
                    with TemporaryFile(dir=directory) as log:
                        docker("logs", name, stdout=log, stderr=log)
                        log.seek(0)
                        with gzip.open(directory / f"{name}.log.gz", "wb", compresslevel=1) as archive:
                            copyfileobj(log, archive)
                else:
                    with (directory / f"{name}.log").open("wb") as log:
                        docker("logs", name, stdout=log, stderr=log)
        finally:
            write_json(directory / "teardown.json", {
                "invalid_setup": isinstance(error, InvalidSetup),
                "error": str(error) if error is not None else None, "exits": exits,
            })
            self.cleanup(record)

    def cleanup(self, record):
        remove_containers(record["id"])
        self.service_runtime(record).remove_volumes()
        if record["phase"] in APP_PHASES:
            self.slice(record).stop()
        self.active.unlink(missing_ok=True)


def queue_counts(output, kinds):
    fields = {"queued", "running", "scheduled_retries", "terminal_failures"}
    try:
        counts = json.loads(output)
        valid = set(counts) == set(kinds) and all(
            isinstance(metrics, dict) and set(metrics) == fields
            and all(type(value) is int and value >= 0 for value in metrics.values())
            for metrics in counts.values()
        )
    except (ValueError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise InvalidSetup("queue inspection must report nonnegative integer counts by declared queue kind")
    return counts


def queue_empty(output, kinds, require_clean):
    return all(
        count == 0
        for metrics in queue_counts(output, kinds).values()
        for field, count in metrics.items()
        if require_clean or field != "terminal_failures"
    )
