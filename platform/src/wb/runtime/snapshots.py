"""Prepare and restore entry deltas over canonical offline archives."""

from hashlib import sha256
import os
from shutil import rmtree
from time import monotonic

from wb import schema
from wb.dataset.storage import load, read_manifest
from wb.runtime import preparation
from wb.runtime.entry import encode, read_json, write_json
from wb.runtime.host import InvalidSetup, RuntimeFailure, check_host, check_ports
from wb.runtime.services import credentials, digest_file

POSTGRES_DELTA = "postgresql-delta.json"
CANONICAL_SERVICES = ("postgresql", "rustfs")
DELTA_BYTES = 64 * 1024
REDIS_BYTES = 8 * 1024**2

# These migration audit fields describe the execution of the command on this
# particular PostgreSQL instance. Compare the applied versions and checksums.
MIGRATION_METADATA = {
    "apalis._sqlx_migrations": ("installed_on", "execution_time"),
    "public.django_migrations": ("applied",),
    "public.doctrine_migration_versions": ("executed_at", "execution_time"),
    "public.goose_db_version": ("tstamp",),
    "public.seaql_migrations": ("applied_at",),
    "wb_queue.river_migration": ("created_at",),
}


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


def check_delta_budget(size):
    if size > DELTA_BYTES:
        raise InvalidSetup(f"PostgreSQL delta exceeds its {DELTA_BYTES:,}-byte budget")


def install_bookkeeping(runtime, entry, build, services, delta):
    services.sql(f"ALTER ROLE wb_entry CONNECTION LIMIT {delta['connections']:d};")
    runtime.entry_command(entry, build, services, "bookkeeping", admin=True)


def apply_delta(runtime, entry, build, services, snapshot, receipt):
    delta = read_json(snapshot / POSTGRES_DELTA)
    if delta != bookkeeping_delta(entry, receipt["key"]):
        raise InvalidSetup("snapshot delta differs from the planned bookkeeping")
    install_bookkeeping(runtime, entry, build, services, delta)
    if "bookkeepingSha256" in receipt and bookkeeping_sha256(entry, services.database()) != receipt["bookkeepingSha256"]:
        raise InvalidSetup("restored schema, connection limit or bookkeeping differs from preparation")


def bookkeeping_sha256(entry, database):
    """Compare the complete schema, migration ledger, sequences and queue baseline."""
    def relation(qualified):
        return ".".join('"' + part.replace('"', '""') + '"' for part in qualified.split("."))

    bookkeeping = entry.data["bookkeeping"]
    queries = ["""
        SELECT rolconnlimit, rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls,
            ARRAY(SELECT pg_get_userbyid(roleid) FROM pg_auth_members WHERE member = r.oid ORDER BY 1)
        FROM pg_roles AS r WHERE rolname = 'wb_entry';
    """]
    for table in sorted(bookkeeping["excludedTables"]):
        columns = ", ".join(f"'{column}'" for column in MIGRATION_METADATA.get(table, ()))
        queries.append(f"SELECT coalesce(jsonb_agg(data ORDER BY data), '[]') FROM "
                       f"(SELECT to_jsonb(t) - ARRAY[{columns}]::text[] AS data FROM {relation(table)} AS t) AS rows;")
    for sequence in sorted(bookkeeping["excludedSequences"]):
        queries.append(f"SELECT last_value, is_called FROM {relation(sequence)};")
    return sha256(encode([schema.schema_dump(database), database.query("\n".join(queries))])).hexdigest()


def shared_directory(runtime, scale, revision, smoke):
    dataset = None if smoke else preparation.dataset_inputs(runtime.root, scale, revision)
    inputs = [1, dataset, {name: runtime.pins[name] for name in CANONICAL_SERVICES},
              digest_file(runtime.root / schema.INDEX_OVERLAY)]
    if smoke:
        inputs.append({path.name: digest_file(path) for path in schema.migration_paths(runtime.root)})
    return runtime.state / "snapshots" / sha256(encode(inputs)).hexdigest()


def shared_entry_key(runtime, entry, build, dataset):
    files = [runtime.root / schema.INDEX_OVERLAY,
             *(entry.repo_path(item["file"]) for item in entry.data["bookkeeping"]["rowLevelSecurity"])]
    return sha256(encode([campaign_key(entry, build, dataset), [digest_file(path) for path in files]])).hexdigest()


def ensure_canonical(runtime, *, scale, revision, smoke, bundle=None, expected=None):
    canonical = shared_directory(runtime, scale, revision, smoke) / "canonical"
    if not canonical.is_dir():
        check_ports()
        canonical.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        publish_shared(runtime, None, None, canonical, scale=scale, revision=revision, smoke=smoke,
                       bundle=bundle, expected=expected)
    return canonical, shared_dataset(canonical, scale, revision, smoke, expected)


def shared_dataset(canonical, scale, revision, smoke, expected=None):
    receipt = read_json(canonical / "receipt.json")
    dataset = receipt["dataset"]
    if (receipt["smoke"] != smoke or set(receipt["archives"]) != set(CANONICAL_SERVICES)
            or "deltaSha256" in receipt or (smoke and dataset is not None)):
        raise InvalidSetup("invalid canonical snapshot receipt")
    if smoke:
        return None
    if ((dataset["scale"], dataset["revision"]) != (scale, revision)
            or (expected is not None and dataset["manifestSha256"] != expected)):
        raise InvalidSetup("canonical snapshot differs from the requested dataset")
    return {name: dataset[name] for name in ("scale", "revision", "manifestSha256")}


def prepare_shared(runtime, entry, build, directory, owner, *, scale, revision, smoke,
                   bundle=None, canonical=None, key=None):
    keys = read_json(canonical / "credentials.json") if canonical else credentials()
    record = runtime.record(entry, "preparing", owner=owner, redis=canonical is not None and entry.redis)
    services = runtime.service_runtime(record, keys)
    try:
        services.create_volumes()
        services.start(fresh=True)
        database = services.database()
        database.verify_image(runtime.root)
        services.create_runtime_role(90)
        schema.apply_migrations(runtime.root, database, "wb_entry")
        lineage = {}
        if canonical is None:
            dataset = None if smoke else preparation.load_and_verify_dataset(
                runtime.root, services, scale=scale, revision=revision, directory=directory, bundle=bundle,
            )
            archive_services = CANONICAL_SERVICES
        else:
            # Verify the legacy pre-load bookkeeping once on an empty database.
            # Startup compares its result with the same command on the restored data.
            base = read_json(canonical / "receipt.json")
            dataset = base["dataset"]
            delta = bookkeeping_delta(entry, key)
            install_bookkeeping(runtime, entry, build, services, delta)
            errors = schema.check_schema(runtime.root, database, entry.data, "wb_entry")
            if errors:
                raise InvalidSetup("\n".join(errors))
            runtime.wait_queue(entry, build, services, timeout=0, require_clean=True)
            delta_path = directory / POSTGRES_DELTA
            write_json(delta_path, delta)
            check_delta_budget(delta_path.stat().st_size)
            if dataset:
                (directory / "dataset-manifest.json").hardlink_to(canonical / "dataset-manifest.json")
            lineage = {
                "key": key, "canonicalSnapshotId": base["snapshotId"],
                "canonicalReceiptSha256": digest_file(canonical / "receipt.json"),
                "deltaSha256": digest_file(delta_path), "bookkeepingSha256": bookkeeping_sha256(entry, database),
            }
            archive_services = ("redis",) if entry.redis else ()
        archive_snapshot(directory, services, keys, lineage | {
            "smoke": smoke, "snapshotId": owner, "dataset": dataset,
        }, archive_services=archive_services)
        if canonical and entry.redis and (directory / "redis.tar").stat().st_size > REDIS_BYTES:
            raise InvalidSetup(f"Redis baseline archive exceeds its {REDIS_BYTES:,}-byte budget")
    finally:
        runtime.cleanup(record)


def publish_shared(runtime, entry, build, target, *, expected=None, **options):
    stage = target.parent / ".pending"
    if stage.exists():
        rmtree(stage)
    stage.mkdir(mode=0o700)
    owner = os.urandom(12).hex()
    try:
        prepare_shared(runtime, entry, build, stage, owner, **options)
        if expected is not None:
            shared_dataset(stage, options["scale"], options["revision"], options["smoke"], expected)
        for path in stage.iterdir():
            with path.open("rb") as stream:
                os.fsync(stream.fileno())
        sync_directory(stage)
        stage.rename(target)
        sync_directory(target.parent)
    finally:
        if not runtime.active.exists():
            rmtree(stage, ignore_errors=True)
            rmtree(runtime.state / "attempts" / owner, ignore_errors=True)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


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
        "credentialsSha256": digest_file(directory / "credentials.json"),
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
            archives = runtime.snapshot_archives(canonical, receipt)
            for service in ("postgresql", "rustfs"):
                archive, expected = archives[service]
                services.restore_archive(service, archive, expected)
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
        # The canonical archive already carries planner statistics. The admin
        # bookkeeping command can still change data beyond the sampled rows.
        verified = preparation.verify_loaded_dataset(runtime.root, services, source, directory, timings,
                                                     entry if canonical else None, analyze=not canonical)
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
