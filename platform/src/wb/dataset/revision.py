"""Bind an immutable logical revision to the checkout's contract and Python lock."""

from gzip import decompress
from hashlib import sha256
import json

from wb.dataset.storage import DatasetError


def published_manifest(record, archive, scale, revision):
    manifest = decompress(archive)
    if (record["scale"], record["revision"], record["manifestSha256"], record["manifestArchiveSha256"]) != (
        scale, revision, sha256(manifest).hexdigest(), sha256(archive).hexdigest(),
    ):
        raise DatasetError("the selected dataset does not match its published revision record")
    logical = json.loads(manifest)
    if (logical["scale"], logical["revision"]) != (scale, revision):
        raise DatasetError("the published dataset manifest has the wrong scale or revision")
    return logical


def bound_manifest_sha256(logical, contract_sha256, lock_sha256):
    inputs = logical["inputs"]
    bound = logical | {"inputs": inputs | {
        "contractSha256": contract_sha256,
        "toolchain": inputs["toolchain"] | {"uv.lock": lock_sha256},
    }}
    # Use the same canonical JSON format as the generator's manifest writer.
    return sha256((json.dumps(bound, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()).hexdigest()
