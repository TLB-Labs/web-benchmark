from hashlib import sha256
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

from wb.dataset.bundle import describe_inputs, generator_sources
from wb.dataset.generator import generate
from wb.dataset.storage import database_footprint, load, read_manifest, snapshot_checks, verify, verify_restore
from wb.runtime.host import InvalidSetup


def dataset_inputs(root):
    return {"inputs": describe_inputs(root), "sources": generator_sources()}


def load_and_verify_dataset(root, services, entry, *, smoke):
    """Prepare and verify the logical dataset while the services are online."""
    if smoke:
        return None
    directory = services.directory
    database = services.database()
    store = services.object_store()
    timings = {}
    with TemporaryDirectory(dir=directory, prefix="logical-") as temporary:
        logical = Path(temporary)
        start = monotonic()
        first = generate(root, logical / "first")
        second = generate(root, logical / "second")
        if first != second:
            raise InvalidSetup("independent dataset generations differ")
        timings["generateTwiceSeconds"] = monotonic() - start

        source = logical / "first"
        manifest_path = source / "manifest.json"
        manifest = read_manifest(root, manifest_path)
        start = monotonic()
        load(source, manifest, database, store)
        timings["loadSeconds"] = monotonic() - start

        start = monotonic()
        verify(manifest, database, store)
        timings["verifySeconds"] = monotonic() - start

        start = monotonic()
        database.psql("--command", "VACUUM (ANALYZE);")
        timings["vacuumAnalyzeSeconds"] = monotonic() - start
        contents = manifest_path.read_bytes()
        (directory / "dataset-manifest.json").write_bytes(contents)

    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parent,
            text=True, capture_output=True, check=False,
        )
        generator_commit = commit.stdout.strip() if commit.returncode == 0 else None
    except FileNotFoundError:
        generator_commit = None
    return {
        "scale": manifest["scale"], "revision": manifest["revision"],
        "manifestSha256": sha256(contents).hexdigest(),
        "generatorCommit": generator_commit,
        "generatorSources": generator_sources(), "databaseBytes": database_footprint(database),
        "restoreChecks": snapshot_checks(database, entry, manifest), "timings": timings,
    }


def verify_restored_dataset(root, snapshot, receipt, services, entry):
    saved = receipt.get("dataset")
    if saved:
        manifest = read_manifest(root, snapshot / "dataset-manifest.json")
        verify_restore(services.database(), services.object_store(), manifest, saved["restoreChecks"], entry)
