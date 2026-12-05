"""Immutable frozen configurations kept with the reviewed checkout."""

from hashlib import sha256
import json
import os
import re
from tempfile import NamedTemporaryFile

from wb.runtime.host import InvalidSetup
from wb.tuning.protocol import registered_value, setting_key

FORMAT = 1
SHA = re.compile(r"[0-9a-f]{64}")
RECEIPT_KEYS = {
    "formatVersion", "entry", "profile", "allocation", "values", "registrationSha256",
    "deploymentSha256", "effectiveSha256", "sweepId", "sweepSha256", "selected", "configurationSha256",
}
RATE_KEY = "bestPassingTuningRate"


def receipt_keys_valid(record):
    return set(record) in (RECEIPT_KEYS, RECEIPT_KEYS | {RATE_KEY}) and (
        RATE_KEY not in record or type(record[RATE_KEY]) is int and record[RATE_KEY] >= 10
    )


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def seal(record):
    return digest({key: value for key, value in record.items() if key != "configurationSha256"})


def receipt_path(root, entry, profile, allocation):
    return root / "tuning" / entry / profile / f"{allocation}.json"


def load_receipt(path, entry, profile, allocation, registration, fixed):
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        record = json.loads(raw)
        sealed = record["configurationSha256"]
        values = record["values"]
        knobs = registration["knobs"]
        if (not receipt_keys_valid(record) or record["formatVersion"] != FORMAT
                or (record["entry"], record["profile"], record["allocation"]) != (entry, profile, allocation)
                or any(not SHA.fullmatch(record[key]) for key in RECEIPT_KEYS if key.endswith("Sha256"))
                or not re.fullmatch(r"[0-9a-f]{24}", record["sweepId"])
                or type(record["selected"]) is not int or not 0 <= record["selected"] < 12
                or sealed != seal(record)
                or record["registrationSha256"] != digest(registration)
                or values.keys() != knobs.keys() | fixed.keys()
                or any(setting_key(values[key]) != setting_key(value) for key, value in fixed.items())
                or any(not registered_value(knob, values[key]) for key, knob in knobs.items())):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise InvalidSetup(f"frozen configuration receipt differs from its seal or registration: {path}") from error
    return record, sha256(raw).hexdigest()


def reference(receipt):
    record, checksum = receipt
    keys = ("configurationSha256", "sweepId", "sweepSha256", "selected", RATE_KEY)
    return {key: record[key] for key in keys if key in record} | {
        "receiptSha256": checksum,
    }


def publish_receipt(path, record):
    """Publish atomically without replacing an existing frozen configuration."""
    sealed = record | {"configurationSha256": seal(record)}
    contents = (json.dumps(sealed, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".freeze-", delete=False) as output:
        temporary = output.name
        try:
            output.write(contents)
            output.flush()
            os.fsync(output.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                existing = json.loads(path.read_bytes())
                scope = RECEIPT_KEYS - {"configurationSha256", "sweepId", "sweepSha256", "selected"}
                if (not receipt_keys_valid(existing) or existing.get("configurationSha256") != seal(existing)
                        or digest({key: existing[key] for key in scope}) != digest({key: sealed[key] for key in scope})):
                    raise InvalidSetup(f"changes to the frozen configuration are refused: {path}") from None
                return existing["configurationSha256"]
            fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            os.unlink(temporary)
    return sealed["configurationSha256"]
