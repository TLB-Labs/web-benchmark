"""Build reports and the Git manifest, correction register and verified catalog."""

from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime
import fcntl
import os
from pathlib import Path
import json
from tempfile import TemporaryDirectory

from wb.benchmark.plan_io import file_record
from wb.campaign.state import write_record
from wb.deployment.evidence import validate_deployment
from wb.results.analysis import summarize, validate_prices
from wb.results.export import export
from wb.results.format import (
    ASSETS_PER_RELEASE, MAX_ASSET_BYTES, NAME, RECORDS, VERSION, check_file, index_unique, json_file, match, require,
    safe_child, validate, write_json,
)
from wb.results.gates import check_gates, execution_digest
from wb.results.release import download
from wb.results.verify import Bundle, verify_bundle


def prices_at(path):
    if path.is_file():
        prices = validate("prices", json_file(path))
        validate_prices(prices)
        return prices
    return None


def summary(bundle, prices):
    return summarize(bundle.campaign, bundle.conditions.values(), bundle.attempts, bundle.phases, prices,
                     sizing_by_attempt=bundle.sizing, deployment=bundle.deployment_context)


def describe(path, role, coverage=None):
    return {"name": path.name, "role": role, "formatVersion": VERSION, **file_record(path)} | (
        {"coverage": coverage} if coverage is not None else {}
    )


def report(root, campaign, destination, prices_path=None, *, deployment_paths=()):
    require(not destination.exists(), "report output already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".report-") as temporary:
        stage = Path(temporary)
        _, coverage = export(root, campaign, stage)
        descriptors = [describe(stage / f"{role}.json", role) for role in (*RECORDS, "plans", "attempt-index")]
        descriptors.extend(describe(stage / name, fields["table"], fields) for name, fields in sorted(coverage.items()))
        prices = None
        if prices_path:
            require(prices_path.is_file(), "price snapshot is missing")
            prices = prices_at(prices_path)
            write_json(stage / "prices.json", prices)
            descriptors.append(describe(stage / "prices.json", "prices"))
        if deployment_paths:
            collected = [validate_deployment(json_file(path)) for path in deployment_paths]
            write_json(stage / "deployment.json", sorted(collected, key=lambda row: row["entry"]))
            descriptors.append(describe(stage / "deployment.json", "deployment"))
        write_json(stage / "summary.json", {"formatVersion": VERSION})
        descriptors.append(describe(stage / "summary.json", "summary"))
        bundle = verify_bundle(stage, descriptors)
        write_json(stage / "summary.json", summary(bundle, prices))
        descriptors[-1] = describe(stage / "summary.json", "summary")
        receipt = {"formatVersion": VERSION, "executionSha256": execution_digest(bundle), "assets": descriptors}
        write_json(stage / "report.json", receipt)
        stage.rename(destination)
        return receipt


def manifest_checks(manifest):
    validate("publication", manifest)
    require(manifest["id"] not in (".", ".."), "invalid result publication ID")
    index_unique(manifest["roster"], lambda row: (row["entry"], row["allocation"]))
    index_unique(manifest["assets"], lambda row: row["name"])
    counts = Counter()
    for asset in manifest["assets"]:
        tag = asset["release"]
        require(match(f"wb-results-{manifest['id'].replace('.', '[.]')}-[0-9]{{3,}}", tag),
                "release tag differs from publication ID")
        suffix = f"/{tag}/{asset['name']}"
        require(asset["locator"] == f"assets{suffix}" or
                (asset["locator"].startswith("https://github.com/") and asset["locator"].endswith(f"/releases/download{suffix}")),
                "asset locator differs from the immutable release path")
        counts[tag] += 1
    require(all(count <= ASSETS_PER_RELEASE for count in counts.values()), "release exceeds the asset limit")
    return manifest


@contextmanager
def assets_at(manifest, source=None, *, scratch=None):
    with TemporaryDirectory(dir=scratch, prefix="wb-verify-") as temporary:
        directory = Path(temporary)
        for asset in manifest["assets"]:
            target = directory / asset["name"]
            if source is None:
                require(asset["locator"].startswith("https://"), "local release requires --assets")
                download(asset, target)
            else:
                tagged = safe_child(source, f"{asset['release']}/{asset['name']}")
                path = tagged if tagged.is_file() else safe_child(source, asset["name"])
                check_file(path, asset)
                target.symlink_to(path)
        yield directory


def verify_publication(manifest, directory):
    manifest_checks(manifest)
    bundle = verify_bundle(directory, manifest["assets"], staged=True)
    require((bundle.campaign["campaignId"], bundle.campaign["analysisCommit"]) ==
            (manifest["campaignId"], manifest["analysisCommit"]), "manifest scope differs from campaign")
    prices = prices_at(directory / "prices.json")
    gates = validate("gates", json_file(directory / "gates.json"))
    require(gates["kind"] == manifest["kind"] and manifest["roster"] == roster(gates),
            "manifest scope differs from the publication gates")
    check_gates(bundle, gates, prices=prices)
    require(json_file(directory / "summary.json") == summary(bundle, prices),
            "summary differs from recomputed values")
    return bundle


def roster(gates):
    return sorted(({"entry": row["entry"], "allocation": row["allocation"]} for row in gates["entries"]),
                  key=lambda row: (row["entry"], row["allocation"]))


def assembled(report_dir, stage, gates, identity, target, timestamp):
    receipt = json_file(report_dir / "report.json")
    require(receipt["formatVersion"] == VERSION and isinstance(receipt["assets"], list), "unsupported report format")
    descriptors = receipt["assets"]
    for asset in descriptors:
        name = asset["name"]
        require(match(r"[a-z0-9][a-z0-9._-]{0,199}", name) and name != "gates.json"
                and 0 < asset["bytes"] <= MAX_ASSET_BYTES, "invalid report artifact descriptor")
        source = safe_child(report_dir, name)
        check_file(source, asset)
        (stage / name).symlink_to(source)
    write_json(stage / "gates.json", validate("gates", gates))
    descriptors = sorted([*descriptors, describe(stage / "gates.json", "gates")], key=lambda row: row["name"])
    manifest = {
        "formatVersion": VERSION, "id": identity, "campaignId": gates["campaignId"],
        "analysisCommit": json_file(stage / "campaign.json")[0]["analysisCommit"], "kind": gates["kind"],
        "publishedAt": timestamp, "roster": roster(gates), "license": "CC0-1.0", "assets": [],
    }
    for index, asset in enumerate(descriptors):
        tag = f"wb-results-{identity}-{1 + index // ASSETS_PER_RELEASE:03d}"
        manifest["assets"].append(asset | {"release": tag, "locator": target.locator(tag, asset["name"])})
    return manifest


def registry(directory):
    manifests = []
    for path in sorted((directory / "manifests").glob("*.json")):
        manifest = manifest_checks(json_file(path))
        require(path.stem == manifest["id"], "Git manifest filename differs from its publication ID")
        manifests.append(manifest)
    corrections = []
    path = directory / "corrections.jsonl"
    if path.is_file():
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                corrections.append(validate("correction", json.loads(line)))
    active_holds(corrections, manifests)
    return manifests, corrections


def active_holds(corrections, manifests):
    seen = set()
    holds = {}
    editions = {row["id"] for row in manifests}
    for row in corrections:
        kind, key = row["disposition"], row["id"]
        require(key not in seen, "duplicate correction ID")
        seen.add(key)
        require(row["publicationId"] is None or row["publicationId"] in editions, "correction refers to unknown edition")
        if kind == "hold":
            require(any(row[k] for k in ("publicationId", "entry", "campaignId")),
                    "hold must name an edition, campaign or entry")
            holds[key] = row
        elif kind == "lift-hold":
            require(row["replacesCorrection"] in holds, "lift references no active hold")
            del holds[row["replacesCorrection"]]
        else:
            require(row["publicationId"] is not None, "edition disposition requires a publication ID")
            require(kind != "superseded" or (row["replacementPublicationId"] in editions
                                            and row["replacementPublicationId"] != row["publicationId"]),
                    "supersession requires a different verified result publication")
    return holds.values()


def applies(correction, manifest, scoped):
    return all(correction[key] in (None, value) for key, value in (
        ("campaignId", manifest["campaignId"]), ("publicationId", manifest["id"]),
        ("entry", scoped["entry"]), ("allocation", scoped["allocation"]),
    ))


def catalog(directory, manifests, corrections):
    held = active_holds(corrections, manifests)
    editions = []
    for manifest in manifests:
        identity = manifest["id"]
        annotations = [row for row in corrections if any(applies(row, manifest, scoped) for scoped in manifest["roster"])]
        state = [row["disposition"] for row in annotations if row["disposition"] in ("withdrawn", "invalidated", "superseded")]
        status = next((code for code in ("withdrawn", "invalidated", "superseded") if code in state), "current")
        entries = []
        for scoped in manifest["roster"]:
            challenges = [row["id"] for row in held if applies(row, manifest, scoped)]
            entries.append(scoped | {"holds": challenges, "eligibleForCurrentComparisons": (
                not challenges and status == "current" and manifest["kind"] == "official"
            )})
        editions.append({
            "id": identity, "campaignId": manifest["campaignId"], "kind": manifest["kind"], "status": status,
            "publishedAt": manifest["publishedAt"], "manifest": f"manifests/{identity}.json",
            "summary": next(asset for asset in manifest["assets"] if asset["role"] == "summary")
            if status != "withdrawn" else None,
            "entries": entries,
            "corrections": annotations,
        })
    write_record(directory / "catalog.json", {"formatVersion": VERSION, "publications": editions})
    return directory / "catalog.json"


@contextmanager
def registry_lock(directory):
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def append_correction(directory, correction):
    with registry_lock(directory):
        return append_locked(directory, correction)


def append_locked(directory, correction):
    manifests, old = registry(directory)
    path = directory / "corrections.jsonl"
    appended = [*old, validate("correction", correction)]
    active_holds(appended, manifests)
    # An O_APPEND write preserves earlier register entries byte-for-byte.
    from wb.benchmark.plan_io import encode

    with path.open("a", encoding="utf-8") as stream:
        stream.write(encode(correction))
        stream.flush()
        os.fsync(stream.fileno())
    return catalog(directory, manifests, appended)


def publish(report_dir, directory, identity, gates, target, *, backup=None):
    with registry_lock(directory):
        return publish_locked(report_dir, directory, identity, gates, target, backup)


def publish_locked(report_dir, directory, identity, gates, target, backup):
    require(match(NAME, identity), "invalid result publication ID")
    manifests, corrections = registry(directory)
    previous = next((row for row in manifests if row["id"] == identity), None)
    timestamp = previous["publishedAt"] if previous else datetime.now(UTC).isoformat()
    with TemporaryDirectory(dir=report_dir.parent, prefix=".publication-") as temporary:
        stage = Path(temporary)
        manifest = manifest_checks(assembled(report_dir, stage, gates, identity, target, timestamp))
        verify_publication(manifest, stage)
        require(previous is None or manifest == previous, "immutable result publication ID already has different evidence")
        held = active_holds(corrections, manifests)
        if previous is None:
            require(not any(applies(challenge, manifest, scoped)
                            for scoped in manifest["roster"] for challenge in held), "active hold blocks publication")
        if backup is not None:
            backup.publish(stage, manifest["assets"], manifest["analysisCommit"])
        target.publish(stage, manifest["assets"], manifest["analysisCommit"])
    if previous is None:
        path = directory / "manifests" / f"{identity}.json"
        path.parent.mkdir(exist_ok=True)
        write_record(path, manifest)
        manifests.append(manifest)
    catalog(directory, sorted(manifests, key=lambda row: row["id"]), corrections)
    return manifest
