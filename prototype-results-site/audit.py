"""Verify a downloaded fixture bundle and recompute one displayed summary."""
import argparse
import hashlib
import json
import statistics
import zipfile
from pathlib import PurePosixPath


def audit(bundle, selected_id):
    with zipfile.ZipFile(bundle) as archive:
        manifest_name = next(name for name in archive.namelist() if name.endswith("-manifest.json"))
        manifest = json.loads(archive.read(manifest_name))
        for file in manifest["downloads"]:
            content = archive.read(PurePosixPath(file["href"]).name)
            if len(content) != file["bytes"] or hashlib.sha256(content).hexdigest() != file["sha256"]:
                raise ValueError(f'Checksum or size mismatch for {file["href"]}')
            if file["role"] == "evidence":
                evidence = json.loads(content)["series"]
            elif file["role"] == "summary":
                summary = json.loads(content)
    if not selected_id:
        selected_id = next(key for key, series in evidence.items()
                           if series["figure_id"] == "capacity"
                           and not series["series_id"].endswith(".candidate"))
    record = evidence[selected_id]
    entry = next(entry for entry in summary["entries"] if entry["id"] == record["series_id"].split(".")[1])
    figure, _, selector, *operation = record["series_id"].split(".")
    if figure == "latency":
        reference = entry["reference"][selector]
        op = operation[0]
        target = reference["latency"] if op == "all" else reference["tails"][op]["p95"]
        column = "p95_ms"
    elif figure == "capacity" and not operation:
        target = entry["capacity"][selector]["throughput"]
        column = "correct_per_second"
    elif figure == "recovery":
        target = entry["recovery"]["seconds"]
        column = "seconds"
    else:
        return manifest, record, None

    values = [row[column] for row in record["blocks"] if row[column] is not None]
    observed = {"median": statistics.median(values), "min": min(values), "max": max(values)}
    if observed != {key: target[key] for key in observed}:
        raise ValueError(f"Stored summary and recomputation differ for {selected_id}")
    return manifest, record, observed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", help="Downloaded fixture bundle ZIP")
    parser.add_argument("evidence_id", nargs="?", help="Evidence ID from the figure record")
    args = parser.parse_args()
    manifest, record, observed = audit(args.bundle, args.evidence_id)
    print(manifest["notice"])
    print(f'Verified summary and evidence checksums for {manifest["publication_id"]}.')
    print(record["series_id"], record["condition_id"])
    if observed:
        print("Recomputed", json.dumps(observed))
    else:
        print("Verified evidence", [block["outcome"] for block in record["blocks"]])


if __name__ == "__main__":
    main()
