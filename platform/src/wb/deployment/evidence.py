"""Recompute unranked deployment metrics from the retained inventories and attempts."""

from collections import defaultdict
from fractions import Fraction
from pathlib import Path
import re

from wb.results.format import index_unique, require, validate

BUILD_REPEATS = 3
START_REPEATS = 10
PROBE_NS = 100_000_000
REQUEST_NS = 5_000_000_000
DEADLINE_NS = 60_000_000_000


def duration_summary(attempts):
    durations = sorted(row["elapsedNS"] for row in attempts if row["outcome"] == "success")
    midpoint = None
    if durations:
        middle = len(durations) // 2
        midpoint = (Fraction(durations[middle]) if len(durations) % 2 else
                    Fraction(durations[middle - 1] + durations[middle], 2))
    return {
        "attempts": len(attempts), "successes": len(durations),
        "medianNS": str(midpoint.numerator) if midpoint is not None and midpoint.denominator == 1 else (
            f"{midpoint.numerator // 2}.5" if midpoint is not None else None
        ),
        "minNS": durations[0] if durations else None, "maxNS": durations[-1] if durations else None,
    }


def summarize_deployment(record):
    source = record["linesOfCode"]["files"]
    packages = record["dependencies"]["packages"]
    direct = sum(row["direct"] for row in packages)
    images = record["images"]
    layers = {}
    per_image = {}
    for name, image in images.items():
        per_image[name] = sum(row["bytes"] for row in image["layers"])
        for row in image["layers"]:
            key = row["digest"]
            require(layers.setdefault(key, row["bytes"]) == row["bytes"], "OCI layer size differs for the same digest")
    builds, starts = record["builds"], record["starts"]
    return {
        "linesOfCode": {category: sum(row["code"] for row in source if row["category"] == category)
                        for category in ("source", "configuration")},
        "dependencies": {"ecosystem": record["dependencies"]["ecosystem"], "direct": direct,
                         "transitiveOnly": len(packages) - direct, "total": len(packages)},
        "compressedImageBytes": {"perImage": per_image, "deduplicatedTotal": sum(layers.values())} if images else None,
        "coldBuild": duration_summary(builds) | {"failures": sum(row["outcome"] == "failed" for row in builds)},
        "coldStart": duration_summary(starts) | {
            "crashes": sum(row["outcome"] == "crash" for row in starts),
            "timeouts": sum(row["outcome"] == "timeout" for row in starts),
        },
    }


def repository_path(path, entry):
    relative = Path(path)
    return (re.fullmatch(r"[A-Za-z0-9_./-]+", path) and
            relative.is_relative_to(Path("implementations") / entry.split("/")[0])
            and all(part not in (".", "..") for part in path.split("/")))


def validate_deployment(record):
    validate("deployment", record)
    source = index_unique(record["linesOfCode"]["files"], lambda row: row["path"])
    dependencies = record["dependencies"]
    index_unique(dependencies["packages"], lambda row: (row["name"], row["version"], row["source"]))
    require(all(repository_path(path, record["entry"]) for path in (*source, *dependencies["files"])),
            "deployment inventory contains a path outside its implementation")
    require(len(record["builds"]) == record["buildRepeats"], "cold build attempt coverage differs")
    require(len(record["starts"]) == (record["startRepeats"] if record["images"] else 0),
            "cold start attempt coverage differs")
    require(not record["images"] or ("nginx" in record["images"] and record["dataset"] is not None),
            "cold starts require the nginx manifest and the prepared dataset")
    for attempt in record["starts"]:
        completed = attempt["elapsedNS"]
        probes = attempt["probes"]
        previous = None
        for probe in probes:
            require(probe["startNS"] <= probe["finishNS"] and probe["startNS"] < DEADLINE_NS
                    and (previous is None or probe["startNS"] >= max(previous["finishNS"], previous["startNS"] + PROBE_NS)),
                    "cold start probe schedule differs")
            previous = probe
        wins = [probe for probe in probes if probe["outcome"] == "correct" and probe["finishNS"] <= DEADLINE_NS]
        if attempt["outcome"] == "success":
            require(probes and wins == [probes[-1]] and wins[0]["finishNS"] == completed,
                    "cold start duration differs from the first correct probe")
        else:
            require(completed is None and (attempt["outcome"] == "crash" or not wins),
                    "unsuccessful cold start has an inconsistent outcome")
    return record


def campaign_context(campaign, records):
    by_entry = index_unique(records, lambda row: row["entry"])
    implementation_sources = defaultdict(dict)
    implementation_entries = defaultdict(list)
    for entry, record in sorted(by_entry.items()):
        validate_deployment(record)
        scope = campaign["entries"].get(entry)
        require(scope is not None and record["commit"] == campaign["benchmarkCommit"]
                and record["entryManifestSha256"] == scope["manifestSha256"],
                "deployment evidence belongs to a different entry revision")
        implementation = entry.split("/")[0]
        implementation_entries[implementation].append(entry)
        files = implementation_sources[implementation]
        for row in record["linesOfCode"]["files"]:
            existing = files.setdefault(row["path"], row)
            require(all(existing[key] == row[key] for key in ("sha256", "code", "category")),
                    "shared deployment source has inconsistent line counts or attribution")
    return {
        "deploymentContext": {
            entry: summarize_deployment(by_entry[entry]) if entry in by_entry else {"unavailable": "deployment-not-collected"}
            for entry in sorted(campaign["entries"])
        },
        "implementationLinesOfCode": {
            implementation: {
                "entries": implementation_entries[implementation],
                **{category: sum(row["code"] for row in files.values() if row["category"] == category)
                   for category in ("source", "configuration")},
            }
            for implementation, files in implementation_sources.items()
        },
    }
