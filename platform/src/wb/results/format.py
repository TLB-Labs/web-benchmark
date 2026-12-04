"""Version 1 JSON records and shared artifact rules."""

from functools import cache
from importlib.resources import files
import json
from pathlib import Path
import re

from jsonschema import Draft202012Validator, FormatChecker

from wb.benchmark.plan_io import encode, file_record

VERSION = 1
RECORDS = ("campaign", "block", "condition", "attempt", "phase")
MAX_ASSET_BYTES = 1024**3
ASSETS_PER_RELEASE = 999
SHA = r"[0-9a-f]{64}"
COMMIT = r"[0-9a-f]{40}"
EXECUTION_ID = r"[0-9a-f]{24}"
NAME = r"[a-z0-9][a-z0-9._-]{0,79}"
ENTRY = r"[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9-]*"
PHASES = ("warmup", "hold", "overload_base", "overload_spike", "overload_recovery")
GROUPS = ("calibration", "search", "confirmation", "reference", "overload")


def json_file(path):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError(f"duplicate JSON key in {path.name}")
        return result

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique,
                      parse_constant=lambda _: fail(f"non-finite JSON number in {path.name}"))


def fail(message):
    raise ValueError(message)


def write_json(path, record):
    path.write_text(encode(record), encoding="utf-8")


@cache
def validator(kind):
    document = json.loads(files("wb").joinpath("schemas", "results", f"{kind}-v1.schema.json").read_text())
    Draft202012Validator.check_schema(document)
    return Draft202012Validator(document, format_checker=FormatChecker())


def validate(kind, value):
    error = next(validator(kind).iter_errors(value), None)
    if error:
        # Validation errors from private evidence must never quote raw values.
        field = ".".join(str(part) for part in error.absolute_schema_path)
        raise ValueError(f"{kind} v1 schema violation at {field}")
    return value


def index_unique(rows, key):
    result = {}
    for row in rows:
        identity = key(row)
        if identity in result:
            raise ValueError("duplicate result record or index key")
        result[identity] = row
    return result


def require(condition, message):
    if not condition:
        fail(message)


def safe_child(root, relative):
    path = root / relative
    require(not Path(relative).is_absolute() and path.resolve().is_relative_to(root.resolve())
            and all(part not in ("", ".", "..") for part in relative.split("/"))
            and not any(candidate.is_symlink() for candidate in (path, *path.parents)
                        if candidate.is_relative_to(root) and candidate != root), "unsafe artifact path")
    return path


def check_file(path, descriptor, *, staged=False):
    require(path.is_file() and (staged or not path.is_symlink()) and
            file_record(path) == {key: descriptor[key] for key in ("sha256", "bytes")},
            f"artifact bytes or SHA-256 mismatch: {path.name}")


def match(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value, re.ASCII) is not None


def rate(tenths):
    return None if tenths is None else str(tenths // 10) + (f".{tenths % 10}" if tenths % 10 else "")
