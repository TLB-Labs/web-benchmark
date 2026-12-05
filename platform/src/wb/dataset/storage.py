from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from wb.dataset.bundle import TABLES, copy_row, describe_inputs
from wb.dataset.model import REVISIONS, SCALES
from wb.dataset.objects import FORMATS
from wb.runtime.services import digest_file
from wb.schema import bookkeeping_exclusions, schema_dump

SETTINGS_SQL = "SET LOCAL TIME ZONE 'UTC';\nSET LOCAL DateStyle TO 'ISO, YMD';\n"
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
OBJECT_KEY = re.compile(r"attachments/[0-9]{8}/WO-[0-9]{4}-[0-9]{6}\.(?:txt|png|pdf|csv)")


class DatasetError(ValueError):
    pass


def read_manifest(root, path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("revision") not in REVISIONS or data.get("scale") not in SCALES:
        raise DatasetError("unsupported dataset scale or revision")
    if data.get("inputs") != describe_inputs(root):
        raise DatasetError("dataset schema, toolchain or contract inputs differ from this checkout")
    tables = data["tables"]
    if set(tables) != set(TABLES):
        raise DatasetError("dataset manifest does not list every canonical table")
    for name, expected in tables.items():
        if type(expected["count"]) is not int or expected["count"] < 0 or (
            type(expected["nextIdentity"]) is not int or expected["nextIdentity"] != expected["count"] + 1
        ) or not SHA256_PATTERN.fullmatch(expected["sha256"]):
            raise DatasetError(f"{name}: invalid count, identity or row hash")
    keys = []
    for item in data["objects"]:
        key = item["key"]
        if not OBJECT_KEY.fullmatch(key) or type(item["sizeBytes"]) is not int or not (
            0 < item["sizeBytes"] <= 10_000_000
        ) or not SHA256_PATTERN.fullmatch(item["sha256"]) or (
            item["mediaType"] != dict(FORMATS)[key.rsplit(".", 1)[1]]
        ):
            raise DatasetError(f"{key}: invalid object manifest entry")
        keys.append(key)
    if len(keys) != tables["attachments"]["count"] or keys != sorted(set(keys)):
        raise DatasetError("object manifest keys must be unique and sorted with one object per attachment")
    return data


def check_bundle(directory, manifest):
    for name, expected in manifest["tables"].items():
        if digest_file(directory / "tables" / f"{name}.copy") != expected["sha256"]:
            raise DatasetError(f"{name}: COPY file SHA-256 differs from the manifest")
    for item in manifest["objects"]:
        path = directory / "objects" / item["key"]
        if path.stat().st_size != item["sizeBytes"] or digest_file(path) != item["sha256"]:
            raise DatasetError(f"{item['key']}: bundle object differs from the manifest")


def load(directory, manifest, database, store):
    check_bundle(directory, manifest)
    if next(store.list_keys(), None) is not None:
        raise DatasetError("loading requires an empty S3 bucket")
    with database.copy_session(stdout=subprocess.DEVNULL) as process:
        target = process.stdin
        target.write(("BEGIN;\nSET LOCAL search_path TO public;\n" + SETTINGS_SQL).encode())
        for name in TABLES:
            if name != "permissions":
                # The canonical migration owns and seeds the immutable permission catalogue.
                target.write(f"COPY public.{name} FROM STDIN;\n".encode())
                with (directory / "tables" / f"{name}.copy").open("rb") as source:
                    shutil.copyfileobj(source, target)
                target.write(b"\\.\n")
            identity = manifest["tables"][name]["nextIdentity"]
            target.write(f"ALTER SEQUENCE public.{name}_id_seq RESTART WITH {identity};\n".encode())
        target.write(b"COMMIT;\n")
    for item in manifest["objects"]:
        store.put(item, directory / "objects" / item["key"])


def verify(manifest, database, store):
    with tempfile.TemporaryFile() as script:
        script.write(("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\nSET LOCAL search_path TO public;\n"
                      + SETTINGS_SQL).encode())
        for name in TABLES:
            script.write(f"\\echo {name}\nCOPY (SELECT * FROM public.{name} ORDER BY id) TO STDOUT;\n".encode())
        script.write(b"\\echo sequences\n")
        for name in TABLES:
            script.write(f"SELECT last_value + CASE WHEN is_called THEN 1 ELSE 0 END "
                         f"FROM public.{name}_id_seq;\n".encode())
        script.write(b"\\echo attachments_manifest\n"
                     b"COPY (SELECT object_key, size_bytes, media_type FROM public.attachments ORDER BY object_key COLLATE \"C\") TO STDOUT;\n"
                     b"\\echo invariants\n")
        directory = Path(__file__).parent
        revision_two = manifest["revision"] == 2
        script.write(f"\\set revision_two {'true' if revision_two else 'false'}\n".encode())
        script.write((directory / "invariants.sql").read_bytes())
        if revision_two:
            script.write((directory / "invariants-v2.sql").read_bytes())
        script.write(b"COMMIT;\n")
        script.seek(0)
        with database.copy_session(stdin=script) as process:
            verify_results(manifest, process.stdout)

    expected = [item["key"] for item in manifest["objects"]]
    actual = sorted(store.list_keys())
    if actual != expected:
        missing = sorted(set(expected) - set(actual))
        extra = sorted(set(actual) - set(expected))
        raise DatasetError(f"object inventory differs from the manifest (missing {missing[:3]}, extra {extra[:3]})")
    for item in manifest["objects"]:
        store.verify(item)


def verify_results(manifest, lines):
    markers = [*TABLES, "sequences"]
    marker = next(lines, b"")
    for name, following in zip(markers, markers[1:], strict=False):
        if marker != f"{name}\n".encode():
            raise DatasetError(f"{name}: missing PostgreSQL COPY results")
        count, digest = 0, sha256()
        for line in lines:
            if line == f"{following}\n".encode():
                marker = line
                break
            digest.update(line)
            count += 1
        expected = manifest["tables"][name]
        if (count, digest.hexdigest()) != (expected["count"], expected["sha256"]):
            raise DatasetError(f"{name}: loaded row count or SHA-256 differs from the manifest")
    for name in TABLES:
        expected = manifest["tables"][name]["nextIdentity"]
        if next(lines, b"") != f"{expected}\n".encode():
            raise DatasetError(f"{name}: identity sequence should issue {expected} next")
    if next(lines, b"") != b"attachments_manifest\n":
        raise DatasetError("missing PostgreSQL attachment inventory")
    for item in manifest["objects"]:
        if next(lines, b"") != copy_row((item["key"], item["sizeBytes"], item["mediaType"])):
            raise DatasetError(f"{item['key']}: attachment metadata differs from the object manifest")
    if next(lines, b"") != b"invariants\n":
        raise DatasetError("missing PostgreSQL invariant results")
    errors = [line.decode("utf-8").strip() for line in lines]
    if errors:
        raise DatasetError("loaded dataset invariants failed: " + "; ".join(errors))


def database_footprint(database):
    sizes = [
        f"pg_total_relation_size('public.{name}')" for name in TABLES
    ]
    return int(database.query("SELECT " + " + ".join(sizes) + ";"))


def snapshot_checks(database, entry, manifest):
    exclusions, _ = bookkeeping_exclusions(database, entry.data["bookkeeping"])
    checksum = sha256(schema_dump(database, exclusions).encode("utf-8")).hexdigest()
    return dataset_sample_checks(database, manifest) | {"schemaSha256": checksum}


def dataset_sample_checks(database, manifest):
    identity = database.query("SELECT system_identifier FROM pg_control_system();").strip()
    samples = [
        f"SELECT to_jsonb(r)::text FROM public.{name} r WHERE id IN (1, {metadata['count']}) ORDER BY id;"
        for name, metadata in manifest["tables"].items() if metadata["count"]
    ]
    samples += [
        f"SELECT last_value, is_called FROM public.{name}_id_seq;" for name in TABLES
    ]
    samples += ["SELECT id, last_number FROM public.work_order_counters ORDER BY id;",
                "SELECT count(*) FROM public.tokens;", "SELECT count(*) FROM public.reports;"]
    rows = database.query(SETTINGS_SQL.replace(" LOCAL", "") + "\n".join(samples))
    return {"databaseSystemIdentifier": identity, "sampleSha256": sha256(rows.encode("utf-8")).hexdigest()}


def verify_restore(database, store, manifest, expected, entry):
    actual = snapshot_checks(database, entry, manifest) if "schemaSha256" in expected else (
        dataset_sample_checks(database, manifest)
    )
    if actual != expected:
        raise DatasetError("restored PostgreSQL identity, schema, representative rows or sequences differ")
    by_type_and_size = {}
    for item in manifest["objects"]:
        by_type_and_size.setdefault((item["mediaType"], item["sizeBytes"]), item)
    for item in by_type_and_size.values():
        store.verify(item)
