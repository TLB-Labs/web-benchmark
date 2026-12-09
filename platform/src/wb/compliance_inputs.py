"""Resolve the inputs to a Small compliance execution from the live runtime."""

from hashlib import sha256
import json
from pathlib import Path

from wb import schema
from wb.contract import COVERAGE, OPENAPI, contract_digest, contract_version, load_yaml
from wb.dataset.revision import bound_manifest_sha256, published_manifest
from wb.dataset.storage import read_manifest
from wb.runtime.cgroups import ALLOCATIONS, cpu_set, require_whole_cores
from wb.runtime.entry import PROFILE, Entry, encode, ingress_files, read_json
from wb.runtime.host import InvalidSetup, docker, run
from wb.runtime.lifecycle import nginx_argv
from wb.runtime.services import GIB, SERVICE_CAPS, digest_file, image_reference


def digest(data):
    return sha256(encode(data)).hexdigest()


def file_digests(root, paths):
    return {str(path.relative_to(root)): digest_file(path) for path in sorted(set(paths))}


def committed_checkout(root):
    if run("git", "-C", root, "status", "--porcelain", "--untracked-files=normal").stdout:
        raise InvalidSetup("qualification requires a clean committed checkout")
    return run("git", "-C", root, "rev-parse", "HEAD").stdout.decode().strip()


def official_dataset(root, scale, revision):
    directory = root / "datasets" / scale / f"v{revision}"
    record_path = directory / "record.json"
    logical = published_manifest(
        read_json(record_path), (directory / "manifest.json.gz").read_bytes(), scale, revision,
    )
    manifest_sha = bound_manifest_sha256(logical, contract_digest(root), digest_file(root / "platform/uv.lock"))
    return {
        "scale": scale, "revision": revision, "manifestSha256": manifest_sha,
        "revisionRecordSha256": digest_file(record_path),
    }


def resolved_processes(runtime, active, entry, build, snapshot):
    services = runtime.service_runtime(active, read_json(snapshot / "credentials.json"))
    bindings = services.bindings()
    specs = {
        "web": (active["web"], entry.web, entry.environment("web", bindings, redact=True)),
    }
    worker_names = iter(active["workers"])
    for worker, process in entry.workers.items():
        for replica in range(1, entry.resources["workerReplicas"][worker] + 1):
            specs[f"worker/{worker}/{replica}"] = (
                next(worker_names), process, entry.environment("workers", bindings, worker, redact=True),
            )

    service_names = {service: services.name(service) for service in services.names}
    containers = {
        item["Name"].removeprefix("/"): item
        for item in json.loads(docker(
            "container", "inspect", active["ingress"], *(name for name, _, _ in specs.values()),
            *service_names.values(),
        ).stdout)
    }

    def container(name, image, argv, environment, *, application=True):
        item = containers[name]
        live = item["Config"]
        env = dict(setting.split("=", 1) for setting in live["Env"])
        actual_argv = [item["Path"], *item["Args"]] if application else live["Cmd"]
        image_digest = (item.get("ImageManifestDescriptor") or {}).get("digest")
        expected_manifest = image.rsplit("@", 1)[-1]
        environment_matches = all(
            env.get(key) == value if value is not None else bool(env.get(key))
            for key, value in environment.items()
        )
        if (
            not item["State"]["Running"]
            or live["Labels"].get("wb.runtime") != active["id"]
            or live["Image"] != image
            or image_digest != expected_manifest
            or tuple(actual_argv) != tuple(argv)
            or item["HostConfig"]["NetworkMode"] != "host"
            or not environment_matches
        ):
            raise InvalidSetup(f"{name} does not match its declared running configuration")
        return {"image": image, "manifestDigest": image_digest, "argv": list(argv), "environment": environment}

    processes = {}
    for role, (name, process, env) in specs.items():
        image = build["images"][process["image"]]
        processes[role] = container(name, image["image"], process["argv"], env)
    processes["nginx"] = container(
        active["ingress"], image_reference(runtime.pins["nginx"]), nginx_argv(entry.allocation), {},
    )
    config = runtime.directory(active) / "nginx"
    templates = ingress_files(entry.protocol)
    for name, contents in templates.items():
        if (config / name).read_bytes() != contents:
            raise InvalidSetup("the running nginx configuration differs from its pin")
    processes["nginx"]["configuration"] = {name: sha256(data).hexdigest() for name, data in templates.items()}

    effective_services = {}
    for service, name in service_names.items():
        env, argv = services.settings(service, redact=True)
        effective = container(name, services.image(service), argv, env, application=False)
        cpus, gib = SERVICE_CAPS[service]
        host = containers[name]["HostConfig"]
        if (host["CpusetCpus"], host["Memory"], host["MemorySwap"]) != (cpus, gib * GIB, gib * GIB):
            raise InvalidSetup(f"{service} does not match its supporting service limits")
        effective_services[service] = effective | {"cpuset": cpus, "memoryBytes": gib * GIB, "swapBytes": 0}
    if entry.redis:
        password_hash = sha256(services.keys["redis"].encode()).hexdigest()
        if (services.directory / "redis.conf").read_text() != services.redis_config(password_hash):
            raise InvalidSetup("the running Redis configuration differs from its pin")
        effective_services["redis"]["configuration"] = services.redis_config("<redacted>")
    if containers[service_names["postgresql"]]["HostConfig"]["ShmSize"] != GIB:
        raise InvalidSetup("PostgreSQL does not match its shared memory setting")
    effective_services["postgresql"]["shmBytes"] = GIB

    commands = {"bookkeeping": entry.data["bookkeeping"]["command"]}
    if entry.data["queue"] is not None:
        commands["queueInspect"] = entry.data["queue"]["inspect"]
    for role, command in commands.items():
        processes[role] = command | {"environment": entry.environment(role, bindings, redact=True)}
    return processes, effective_services


def resolved_topology(entry, services):
    mask, memory = ALLOCATIONS[entry.allocation]
    cpus = cpu_set(mask)
    for service in services.values():
        cpus |= cpu_set(service["cpuset"])
    for mask_to_check in (mask, *(service["cpuset"] for service in services.values())):
        require_whole_cores(mask_to_check)
    cpu_topology = Path("/sys/devices/system/cpu")
    return {
        "application": {"cpuset": mask, "memoryBytes": memory, "swapBytes": 0, "cpuQuota": None},
        "smtSiblings": {
            str(cpu): sorted(cpu_set((cpu_topology / f"cpu{cpu}/topology/thread_siblings_list").read_text().strip()))
            for cpu in sorted(cpus)
        },
    }


def bind(runtime, active, *, official=None, tuning_entry=None, entry=None, build=None):
    root = runtime.root
    commit = committed_checkout(root)
    entry = tuning_entry or entry or Entry(root, root / active["entry"], active["allocation"], runtime.state, runtime.pins)
    if (active["entry"], active["allocation"]) != (entry.relative, entry.allocation):
        raise InvalidSetup("running attempt belongs to a different entry or allocation")
    if tuning_entry is None:
        frozen = entry.freeze_reference()
        if "tuningValues" in active or active.get("frozen") != frozen:
            raise InvalidSetup("running attempt differs from the frozen configuration")
    elif active.get("tuningValues") != entry.tuning_values or entry.receipt:
        raise InvalidSetup("running attempt differs from its registered tuning trial")
    if build is None:
        build = entry.built_images()
    snapshot = Path(active["snapshot"])
    dataset_path = snapshot / "dataset-manifest.json"
    if not dataset_path.is_file():
        raise InvalidSetup("start an attempt from a verified snapshot")
    dataset = read_manifest(root, dataset_path)
    scale = official["scale"] if official else "small"
    if dataset["scale"] != scale or (official and dataset["revision"] != official["revision"]):
        raise InvalidSetup("running snapshot has a different dataset revision")
    campaign_snapshot = active.get("campaignSnapshot", False)
    if campaign_snapshot:
        if official is None:
            raise InvalidSetup("campaign snapshot requires an official dataset selection")
        prepared, receipt = snapshot, runtime.campaign_receipt(entry, build, snapshot, official)
    else:
        prepared, receipt = runtime.prepared(entry, build, scale, dataset["revision"])
    restore = active.get("restore", {})
    if (
        active.get("buildKey") != build["key"] or prepared != snapshot or receipt["smoke"]
        or restore.get("receiptSha256") != digest_file(snapshot / "receipt.json")
        or restore.get("snapshotId") != receipt["snapshotId"]
        or digest_file(dataset_path) != receipt["dataset"]["manifestSha256"]
        or (official and receipt["dataset"]["manifestSha256"] != official["manifestSha256"])
        or "deltaApplySeconds" not in restore
        or "restoredDatasetChecksSeconds" not in restore
    ):
        raise InvalidSetup("start a fresh attempt from the matching verified snapshot")
    pin = {"version": contract_version(load_yaml(OPENAPI, (root / OPENAPI).read_bytes())),
           "sha256": contract_digest(root)}
    if entry.data["contract"] != pin:
        raise InvalidSetup("entry and compliance contract pins must agree")

    processes, services = resolved_processes(runtime, active, entry, build, snapshot)
    topology = resolved_topology(entry, services)
    placement = runtime.slice(active).verify((active["ingress"], active["web"], *active["workers"]))

    effective_inputs = {
        "processes": processes, "services": services, "topology": topology, "contract": pin,
        "schema": file_digests(root, [
            *schema.canonical_paths(root),
            *(entry.repo_path(item["file"]) for item in entry.data["bookkeeping"]["rowLevelSecurity"]),
        ]),
    }
    effective = digest(effective_inputs)
    if tuning_entry is not None:
        if not official or receipt["dataset"]["manifestSha256"] != official["manifestSha256"]:
            raise InvalidSetup("tuning requires a verified snapshot of its registered dataset")
        return {
            "deploymentSha256": entry.deployment_sha256(build), "effectiveSha256": effective, "values": entry.values,
        }, {"commit": commit, "entryManifestSha256": digest_file(entry.path), "buildKey": build["key"]}
    # A baseline freeze binds declared inputs. Qualification records the first verified live inputs.
    if "effectiveSha256" in entry.receipt[0] and effective != entry.receipt[0]["effectiveSha256"]:
        raise InvalidSetup("running inputs differ from the frozen configuration")

    manifest = {key: value for key, value in entry.data.items() if key != "review"}
    for field in ("resources", "tuning"):
        manifest[field] = {PROFILE: {entry.allocation: entry.data[field][PROFILE][entry.allocation]}}
    build_inputs = entry.data["build"]
    platform = root / "platform"
    wb = platform / "src/wb"
    rules = [
        *(wb / "runtime").rglob("*.py"), *(wb / "schemas").glob("*.json"),
        *(wb / name for name in ("compliance.py", "compliance_inputs.py", "contract.py", "manifest.py",
                                "postgresql.py", "schema.py", "s3.py")),
        *(wb / "tuning").glob("*.py"),
        platform / "pyproject.toml",
    ]
    review_inputs = {
        "entry": entry.id, "profile": PROFILE, "allocation": entry.allocation, "resolvedManifest": manifest,
        # The resolved manifest above covers entry.yaml without its review block.
        # Digesting the file itself would bind the review scope to its own value.
        "sources": file_digests(root, [path for path in (entry.repo_path(path)
                                                         for paths in entry.data["sourceFiles"].values()
                                                         for path in paths) if path != entry.path]
                                + [entry.repo_path(entry.data["sourceRecord"])]),
        "locks": file_digests(root, [
            *(entry.repo_path(path) for path in build_inputs["dependencyManifests"] + build_inputs["dependencyLocks"]),
            *(entry.repo_path(build_inputs[key]) for key in ("toolchainLock", "artifactLock")),
            *(platform / name for name in ("uv.lock", "toolchain.lock.toml", "services.lock.toml")),
        ]),
        "images": {name: {key: image[key] for key in ("image", "config")} for name, image in build["images"].items()},
        **effective_inputs, "servicePins": runtime.pins, "frozen": frozen,
        "platformRules": file_digests(root, rules),
    }
    if official:
        # Measurement and replay bind to the retained Small qualification's logical identity.
        small_dataset = official_dataset(root, "small", dataset["revision"])
    else:
        small_dataset = receipt["dataset"]
        if small_dataset["manifestSha256"] != official_dataset(root, "small", small_dataset["revision"])["manifestSha256"]:
            raise InvalidSetup("Small snapshot differs from the published dataset revision bound to this checkout")
    configuration = {
        **review_inputs, "reviewedInputSha256": digest(review_inputs),
        "suite": file_digests(root, [*(root / "compliance").rglob("*.py"), root / COVERAGE]),
        "small": {key: small_dataset[key] for key in ("scale", "revision", "manifestSha256")},
    }
    return configuration, {
        "commit": commit,
        "entryManifestSha256": digest_file(entry.path),
        "review": {key: entry.data["review"][key] for key in ("kind", "status", "scope")
                   if key in entry.data["review"]},
        "buildKey": build["key"],
        "ociArchiveSha256": {name: image["sha256"] for name, image in build["images"].items()},
        "snapshot": {"id": receipt["snapshotId"], "archives": receipt["archives"],
                     "receiptSha256": restore["receiptSha256"], "restore": restore},
        "placement": placement,
    }
