"""Versioned, content-addressed plan spool for the campaign executor."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from wb.contract import contract_digest
from wb.dataset.model import Stream, ATTACHMENT_BANDS
from wb.dataset.objects import FORMATS, content
from wb.runtime.services import digest_file

PLAN_VERSION = 1


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"


def file_record(path):
    return {"sha256": digest_file(path), "bytes": path.stat().st_size}


def uploads(directory, seed):
    directory.mkdir()
    files = {}
    for band, size in enumerate(ATTACHMENT_BANDS):
        for variant, (extension, media) in enumerate(FORMATS):
            for sample in range(4):
                key = f"{band}-{variant}-{sample}"
                path = directory / f"{key}.{extension}"
                body = content(extension, f"batch-{sample:02d}", size, Stream("workload", seed, key))
                path.write_bytes(body)
                files[str(path.relative_to(directory.parent))] = {
                    **file_record(path), "mediaType": media,
                }
    return files


def seal(root, output, seed, dataset, phases, make_slots, *, proof=None, kind="capacity"):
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
            path = directory / file_name
            counts, orgs, roles, guards = Counter(), Counter(), Counter(), Counter()
            seen = 0
            with path.open("w", encoding="utf-8") as stream:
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
                        inventory.update(uploads(directory / "uploads", seed))
                        made_uploads = True
                    stream.write(encode(slot))
            if seen != phase.count:
                raise ValueError(f"{phase.name}: expected {phase.count} slots, got {seen}")
            inventory[file_name] = file_record(path)
            manifest["phases"].append({
                **phase.record(), "plan": file_name,
                "mix": {"operations": counts, "organisations": orgs, "roles": roles, "guards": guards},
            })
        if proof is not None:
            path = directory / "stock.json"
            path.write_text(encode(proof()), encoding="utf-8")
            inventory[path.name] = file_record(path)
        manifest["users"] = sorted(users, key=int)
        payload = encode(manifest).encode()
        manifest["sha256"] = sha256(payload).hexdigest()
        (directory / "plan.json").write_text(encode(manifest), encoding="utf-8")
        directory.rename(output)
    return manifest


def open_plan(directory):
    manifest = json.loads((directory / "plan.json").read_text(encoding="utf-8"))
    digest = manifest.pop("sha256")
    if (manifest["version"] != PLAN_VERSION or manifest["workloadRevision"] != 1
            or digest != sha256(encode(manifest).encode()).hexdigest()):
        raise ValueError("plan seal or format version does not match")
    for name, spec in manifest["files"].items():
        path = directory / name
        if not path.resolve().is_relative_to(directory.resolve()) or path.is_symlink() or file_record(path) != {
            key: spec[key] for key in ("sha256", "bytes")
        }:
            raise ValueError(f"plan artifact differs from the seal: {name}")
    for phase in manifest["phases"]:
        if phase["plan"] not in manifest["files"] or phase["plan"] != f'{phase["id"]}.jsonl':
            raise ValueError("phase must reference its sealed slot file")
    manifest["sha256"] = digest
    return manifest


def slots(directory, phase):
    with (directory / phase["plan"]).open() as source:
        for line in source:
            yield json.loads(line)


def seal_capacity(root, output, seed, dataset, phases, catalog, *, stock_proof=True):
    from wb.benchmark.planner import Planner

    planner = Planner(catalog, seed)
    planner.plan(phases)

    def proof():
        return {"status": "allocated", "independentReservations": [
            {"organisationSize": size, "organisationId": str(org), "membershipId": member, "guard": guard, "legs": count}
            for (size, org, member, guard), count in sorted(planner.usage.items())
        ]}

    return seal(root, output, seed, dataset, phases, planner.slots, proof=proof if stock_proof else None)
