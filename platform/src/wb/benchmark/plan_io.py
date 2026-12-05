"""Versioned, content-addressed plan spool for the campaign executor."""

from collections import Counter
from contextlib import contextmanager
import gzip
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
import zlib

from wb.contract import contract_digest
from wb.dataset.model import Stream, ATTACHMENT_BANDS
from wb.dataset.objects import FORMATS, content
from wb.runtime.services import digest_file

PLAN_VERSION = 1


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"


def file_record(path, *, compressed=False):
    if not compressed:
        return {"sha256": digest_file(path), "bytes": path.stat().st_size}
    checksum, size = sha256(), 0
    try:
        with gzip.open(path, "rb") as source:
            while chunk := source.read(1024**2):
                checksum.update(chunk)
                size += len(chunk)
    except (gzip.BadGzipFile, EOFError, zlib.error) as error:
        raise ValueError(f"invalid compressed plan artifact: {path.name}") from error
    return {"sha256": checksum.hexdigest(), "bytes": size}


def artifact_path(directory, name, compress):
    return directory / (f"{name}.gz" if compress else name)


@contextmanager
def artifact_writer(path, compress):
    with path.open("wb") as stream:
        if compress:
            with gzip.GzipFile(filename="", fileobj=stream, mode="wb", compresslevel=6, mtime=0) as archive:
                yield archive
        else:
            yield stream


def uploads(directory, seed, *, compress=False):
    directory.mkdir()
    files = {}
    for band, size in enumerate(ATTACHMENT_BANDS):
        for variant, (extension, media) in enumerate(FORMATS):
            for sample in range(4):
                key = f"{band}-{variant}-{sample}"
                name = f"{key}.{extension}"
                path = artifact_path(directory, name, compress)
                body = content(extension, f"batch-{sample:02d}", size, Stream("workload", seed, key))
                with artifact_writer(path, compress) as output:
                    output.write(body)
                files[f"uploads/{name}"] = {
                    **file_record(path, compressed=compress), "mediaType": media,
                }
    return files


def seal(root, output, seed, dataset, phases, make_slots, *, proof=None, kind="capacity", compress=False):
    output = output.absolute()
    if output.exists():
        raise ValueError(f"plan output already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".wb-plan-", dir=output.parent) as temporary:
        directory = Path(temporary) / "plan"
        directory.mkdir()
        inventory = {}
        users = set()
        manifest = {
            "version": PLAN_VERSION, "workloadRevision": 1, "kind": kind, "seed": str(seed), "dataset": dataset,
            "contractSha256": contract_digest(root), "phases": [], "files": inventory,
        }
        made_uploads = False
        for phase in phases:
            file_name = f"{phase.name}.jsonl"
            path = artifact_path(directory, file_name, compress)
            counts, orgs, roles, guards = Counter(), Counter(), Counter(), Counter()
            seen = 0
            with artifact_writer(path, compress) as stream:
                for slot in make_slots(phase):
                    if slot["ordinal"] != seen:
                        raise ValueError(f"{phase.name}: missing or reordered plan slot {seen}")
                    seen += 1
                    users.add(slot["actor"]["userId"])
                    counts[slot["operation"]] += 1
                    orgs[slot["organisationId"]] += 1
                    roles[slot["actor"]["role"]] += 1
                    guards[slot["guard"]] += 1
                    if "upload" in slot and not made_uploads:
                        inventory.update(uploads(directory / "uploads", seed, compress=compress))
                        made_uploads = True
                    stream.write(encode(slot).encode())
            if seen != phase.count:
                raise ValueError(f"{phase.name}: expected {phase.count} slots, got {seen}")
            inventory[file_name] = file_record(path, compressed=compress)
            manifest["phases"].append({
                **phase.record(), "plan": file_name,
                "mix": {"operations": counts, "organisations": orgs, "roles": roles, "guards": guards},
            })
        if proof is not None:
            path = artifact_path(directory, "stock.json", compress)
            with artifact_writer(path, compress) as stream:
                stream.write(encode(proof()).encode())
            inventory["stock.json"] = file_record(path, compressed=compress)
        manifest["users"] = sorted(users, key=int)
        payload = encode(manifest).encode()
        manifest["sha256"] = sha256(payload).hexdigest()
        if compress:
            # Storage encoding does not change the seal used for publication and replay.
            manifest["compression"] = "gzip"
        (directory / "plan.json").write_text(encode(manifest), encoding="utf-8")
        directory.rename(output)
    return manifest


def open_plan(directory):
    manifest = json.loads((directory / "plan.json").read_text(encoding="utf-8"))
    digest = manifest.pop("sha256")
    compression = manifest.pop("compression", None)
    if (manifest["version"] != PLAN_VERSION or manifest["workloadRevision"] != 1
            or compression not in (None, "gzip")
            or digest != sha256(encode(manifest).encode()).hexdigest()):
        raise ValueError("plan seal or format version does not match")
    for name, spec in manifest["files"].items():
        path = artifact_path(directory, name, compression == "gzip")
        expected = {key: spec[key] for key in ("sha256", "bytes")}
        if (not path.resolve().is_relative_to(directory.resolve()) or path.is_symlink()
                or file_record(path, compressed=compression == "gzip") != expected):
            raise ValueError(f"plan artifact differs from the seal: {name}")
    for phase in manifest["phases"]:
        if phase["plan"] not in manifest["files"] or phase["plan"] != f'{phase["id"]}.jsonl':
            raise ValueError("phase must reference its sealed slot file")
    manifest["sha256"] = digest
    if compression:
        manifest["compression"] = compression
    return manifest


def slots(directory, phase, *, compressed=False):
    path = artifact_path(directory, phase["plan"], compressed)
    with gzip.open(path, "rb") if compressed else path.open("rb") as source:
        for line in source:
            yield json.loads(line)


@contextmanager
def runner_plan(directory, manifest, output):
    if manifest.get("compression") != "gzip":
        yield directory
        return
    # k6 consumes the same bytes and layout as an ordinary sealed plan.
    with TemporaryDirectory(prefix=".wb-run-plan-", dir=output) as temporary:
        target = Path(temporary)
        logical = {key: value for key, value in manifest.items() if key != "compression"}
        (target / "plan.json").write_text(encode(logical), encoding="utf-8")
        for name in manifest["files"]:
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(artifact_path(directory, name, True), "rb") as source, path.open("wb") as destination:
                copyfileobj(source, destination)
        yield target


def seal_capacity(root, output, seed, dataset, phases, catalog, *, stock_proof=True, compress=False):
    from wb.benchmark.planner import Planner

    planner = Planner(catalog, seed)
    planner.plan(phases)

    def proof():
        return {"status": "allocated", "independentReservations": [
            {"organisationSize": size, "organisationId": str(org), "membershipId": member, "guard": guard, "legs": count}
            for (size, org, member, guard), count in sorted(planner.usage.items())
        ]}

    return seal(root, output, seed, dataset, phases, planner.slots, proof=proof if stock_proof else None,
                compress=compress)
