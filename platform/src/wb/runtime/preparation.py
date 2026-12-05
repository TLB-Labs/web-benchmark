from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

from wb.dataset.bundle import describe_inputs, generator_sources
from wb.dataset.generator import generate
from wb.dataset.storage import (
    database_footprint, dataset_sample_checks, load, read_manifest, snapshot_checks, verify, verify_restore,
)
from wb.runtime.host import InvalidSetup


def dataset_inputs(root, scale, revision):
    return {"scale": scale, "revision": revision, "inputs": describe_inputs(root), "sources": generator_sources()}


def load_and_verify_dataset(root, services, *, scale, revision, directory, bundle=None):
    """Load and verify the entry-neutral canonical dataset."""
    if bundle is not None:
        return load_bundle(root, services, bundle, directory, {})

    timings = {}
    with TemporaryDirectory(dir=directory, prefix="logical-") as temporary:
        logical = Path(temporary)
        start = monotonic()
        source = logical / "first"
        duplicate = logical / "second"
        first = generate(root, source, scale, revision=revision)
        first_ready = monotonic()
        second = generate(root, duplicate, scale, revision=revision)
        second_ready = monotonic()
        if first != second:
            raise InvalidSetup("independent dataset generations differ")
        timings["generateFirstSeconds"] = first_ready - start
        timings["generateSecondSeconds"] = second_ready - first_ready
        timings["generateTwiceSeconds"] = second_ready - start
        shutil.rmtree(duplicate)

        result = load_bundle(root, services, source, directory, timings)

    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parent,
            text=True, capture_output=True, check=False,
        )
        generator_commit = commit.stdout.strip() if commit.returncode == 0 else None
    except FileNotFoundError:
        generator_commit = None
    return result | {"generatorCommit": generator_commit, "generatorSources": generator_sources()}


def load_bundle(root, services, bundle, directory, timings):
    manifest_path = bundle / "manifest.json"
    manifest = read_manifest(root, manifest_path)
    started = monotonic()
    load(bundle, manifest, services.database(), services.object_store())
    timings["loadSeconds"] = monotonic() - started
    result = verify_loaded_dataset(root, services, manifest_path, directory, timings)
    return result | {
        "bundleTableBytes": sum((bundle / "tables" / f"{name}.copy").stat().st_size for name in manifest["tables"]),
        "bundleObjectBytes": sum(item["sizeBytes"] for item in manifest["objects"]),
        "restoreChecks": dataset_sample_checks(services.database(), manifest),
    }


def verify_loaded_dataset(root, services, manifest_path, directory, timings, entry=None, *, analyze=True):
    manifest = read_manifest(root, manifest_path)
    database = services.database()
    start = monotonic()
    verify(manifest, database, services.object_store())
    timings["verifySeconds"] = monotonic() - start

    if analyze:
        start = monotonic()
        database.psql("--command", "VACUUM (ANALYZE);")
        timings["vacuumAnalyzeSeconds"] = monotonic() - start
    contents = manifest_path.read_bytes()
    (directory / "dataset-manifest.json").write_bytes(contents)

    database_bytes = database_footprint(database)
    shared_buffers = int(database.query("SELECT pg_size_bytes(current_setting('shared_buffers'));"))
    if manifest["scale"] == "enterprise" and database_bytes <= shared_buffers:
        raise InvalidSetup("Enterprise tables and indexes must exceed PostgreSQL shared_buffers")

    result = {
        "scale": manifest["scale"], "revision": manifest["revision"],
        "manifestSha256": sha256(contents).hexdigest(),
        "databaseBytes": database_bytes, "sharedBuffersBytes": shared_buffers, "timings": timings,
    }
    if entry is not None:
        result["restoreChecks"] = snapshot_checks(database, entry, manifest)
    return result


def verify_restored_dataset(root, snapshot, receipt, services, entry):
    saved = receipt.get("dataset")
    if saved:
        manifest = read_manifest(root, snapshot / "dataset-manifest.json")
        # Shared restores compare the full schema as part of the bookkeeping fingerprint.
        verify_restore(services.database(), services.object_store(), manifest, saved["restoreChecks"],
                       None if "bookkeepingSha256" in receipt else entry)
