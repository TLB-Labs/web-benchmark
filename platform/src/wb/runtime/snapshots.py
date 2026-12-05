"""Prepare campaign snapshots from a shared, entry-neutral dataset."""

from hashlib import sha256
from time import monotonic

from wb import schema
from wb.dataset.storage import load, read_manifest
from wb.runtime import preparation
from wb.runtime.entry import encode, read_json, write_json
from wb.runtime.host import InvalidSetup, RuntimeFailure, check_host, check_ports
from wb.runtime.services import credentials, digest_file

POSTGRES_DELTA = "postgresql-delta.json"


def campaign_key(entry, build, dataset):
    # Allocation affects runtime placement. Only inputs consumed by preparation
    # affect the offline volumes and determine whether they can be shared.
    roles = {role: entry.data["environment"][role] for role in ("bookkeeping", "queueInspect")}
    settings = {setting["value"]: entry.values[setting["value"]]
                for role in roles.values() for setting in role["settings"].values() if setting["kind"] == "frozen"}
    images = {name: image["image"] for name, image in build["images"].items()}
    inputs = [entry.id, build["key"], images, entry.pins, dataset, entry.redis,
              entry.resources["postgresqlMaxConnections"],
              entry.data["bookkeeping"], entry.data["queue"], roles, settings]
    return sha256(encode(inputs)).hexdigest()


def bookkeeping_delta(entry, key):
    return {
        "key": key,
        "connections": entry.resources["postgresqlMaxConnections"],
        "command": entry.data["bookkeeping"]["command"],
    }


def install_bookkeeping(runtime, entry, build, services, delta):
    services.sql(f"ALTER ROLE wb_entry CONNECTION LIMIT {delta['connections']:d};")
    runtime.entry_command(entry, build, services, "bookkeeping", admin=True)


def apply_delta(runtime, entry, build, services, snapshot, receipt):
    delta = read_json(snapshot / POSTGRES_DELTA)
    if delta != bookkeeping_delta(entry, receipt["key"]):
        raise InvalidSetup("snapshot delta differs from the planned bookkeeping")
    install_bookkeeping(runtime, entry, build, services, delta)


def archive_snapshot(directory, services, keys, receipt, *, archive_services=None):
    exits = services.stop()
    if set(exits) != {services.name(service) for service in services.names} or any(
        item["forced"] or item["oom_killed"] or item["code"] not in (0, 143) for item in exits.values()
    ):
        raise InvalidSetup("supporting services did not stop cleanly for an offline snapshot")
    archives, sizes = {}, {}
    started = monotonic()
    names = services.names if archive_services is None else archive_services
    for service in names:
        path = directory / f"{service}.tar"
        services.archive(service, path)
        archives[service] = digest_file(path)
        sizes[service] = path.stat().st_size
    write_json(directory / "credentials.json", keys)
    write_json(directory / "receipt.json", receipt | {
        "archives": archives, "archiveBytes": sizes, "archiveSeconds": monotonic() - started,
    })


def prepare_campaign_snapshot(runtime, entry, build, dataset, bundle, directory, owner, *, canonical=None):
    if runtime.active.exists():
        raise RuntimeFailure("stop the active runtime before preparing")
    check_host(ci_without_slice=runtime.ci_without_slice)
    check_ports()
    manifest_path = (canonical / "dataset-manifest.json") if canonical else (bundle / "manifest.json")
    contents = manifest_path.read_bytes()
    if sha256(contents).hexdigest() != dataset["manifestSha256"]:
        raise InvalidSetup("snapshot source differs from the official dataset")
    source = directory / "dataset-manifest.json"
    source.write_bytes(contents)
    keys = read_json(canonical / "credentials.json") if canonical else credentials()
    record = runtime.record(entry, "preparing", owner=owner, redis=entry.redis if canonical else False)
    services = runtime.service_runtime(record, keys)
    try:
        services.create_volumes()
        timings, lineage = {}, {}
        archive_services = None
        if canonical:
            receipt = read_json(canonical / "receipt.json")
            runtime.verify_snapshot(canonical, receipt)
            for service in ("postgresql", "rustfs"):
                services.archive(service, canonical / f"{service}.tar", restore=True)
            services.start()
            services.database().verify_image(runtime.root)
            key = campaign_key(entry, build, dataset)
            delta = bookkeeping_delta(entry, key)
            install_bookkeeping(runtime, entry, build, services, delta)
            errors = schema.check_schema(runtime.root, services.database(), entry.data, "wb_entry")
            if errors:
                raise InvalidSetup("\n".join(errors))
            lineage = {"canonicalSnapshotId": receipt["snapshotId"],
                       "canonicalReceiptSha256": digest_file(canonical / "receipt.json")}
        else:
            services.start(fresh=True)
            database = services.database()
            database.verify_image(runtime.root)
            services.create_runtime_role(90)
            schema.apply_migrations(runtime.root, database, "wb_entry")
            started = monotonic()
            load(bundle, read_manifest(runtime.root, source), database, services.object_store())
            timings["loadSeconds"] = monotonic() - started
            key = dataset["manifestSha256"]
        verified = preparation.verify_loaded_dataset(runtime.root, services, source, directory, timings,
                                                     entry if canonical else None)
        if canonical:
            runtime.wait_queue(entry, build, services, timeout=0, require_clean=True)
            delta_path = directory / POSTGRES_DELTA
            write_json(delta_path, delta)
            lineage["deltaSha256"] = digest_file(delta_path)
            archive_services = ["redis"] if entry.redis else []
        archive_snapshot(directory, services, keys, lineage | {
            "key": key, "smoke": False, "snapshotId": owner, "dataset": verified,
        }, archive_services=archive_services)
    finally:
        runtime.cleanup(record)
