from contextlib import ExitStack
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from wb.contract import contract_digest
from wb.runtime.services import digest_file
from wb.schema import migration_paths

# Dependency order for COPY. Each table's column order is fixed by the canonical migration.
TABLES = (
    "organisations", "users", "permissions", "roles", "role_permissions", "memberships",
    "customers", "projects", "work_order_counters", "work_orders", "tasks", "comments",
    "attachments", "tokens", "reports", "notifications", "notification_events", "activity_records",
)


def jsonb(value):
    if isinstance(value, dict):
        # PostgreSQL jsonb's object order is length, then UTF-8 byte order.
        return {key: jsonb(value[key]) for key in sorted(value, key=lambda k: (len(k.encode()), k.encode()))}
    if isinstance(value, list):
        return [jsonb(element) for element in value]
    return value


COPY_ESCAPES = str.maketrans({"\\": r"\\", "\n": r"\n", "\r": r"\r", "\t": r"\t", "\b": r"\b", "\f": r"\f", "\v": r"\v"})


def copy_field(value):
    if value is None:
        return r"\N"
    if isinstance(value, bool):
        return "t" if value else "f"
    if isinstance(value, datetime):
        stamp = value.strftime("%Y-%m-%d %H:%M:%S")
        fraction = f".{value.microsecond:06d}".rstrip("0") if value.microsecond else ""
        return stamp + fraction + "+00"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (dict, list)):
        value = json.dumps(jsonb(value), ensure_ascii=False)
    return str(value).translate(COPY_ESCAPES)


def copy_row(values):
    return ("\t".join(map(copy_field, values)) + "\n").encode("utf-8")


def describe_inputs(root):
    return {
        "schema": {str(path.relative_to(root)): digest_file(path) for path in migration_paths(root)},
        "toolchain": {name: digest_file(root / "platform" / name) for name in ("toolchain.lock.toml", "uv.lock")},
        "contractSha256": contract_digest(root),
    }


def generator_sources():
    directory = Path(__file__).parent
    return {name: digest_file(directory / name) for name in (
        "model.py", "generator.py", "history.py", "objects.py", "bundle.py", "storage.py", "invariants.sql",
        "invariants-v2.sql",
    )}


class Bundle:
    def __init__(self, directory, files):
        self.directory = directory
        (directory / "tables").mkdir()
        (directory / "objects").mkdir()
        self.files = {
            name: files.enter_context((directory / "tables" / f"{name}.copy").open("wb"))
            for name in TABLES
        }
        self.counts = dict.fromkeys(TABLES, 0)
        self.hashes = {name: sha256() for name in TABLES}
        self.objects = []

    def next_id(self, table):
        return self.counts[table] + 1

    def row(self, table, *columns):
        if columns[0] != self.next_id(table):
            raise ValueError(f"{table}: expected primary-key order")
        line = copy_row(columns)
        self.files[table].write(line)
        self.hashes[table].update(line)
        self.counts[table] += 1

    def object(self, key, body, media_type):
        path = self.directory / "objects" / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        self.objects.append({
            "key": key, "sizeBytes": len(body), "sha256": sha256(body).hexdigest(), "mediaType": media_type,
        })

    def tables(self):
        return {
            name: {
                "count": self.counts[name], "sha256": self.hashes[name].hexdigest(),
                "nextIdentity": self.counts[name] + 1,
            }
            for name in TABLES
        }


def write_bundle(output, populate):
    output = output.absolute()
    if output.exists():
        raise ValueError(f"dataset output already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix=".wb-dataset-") as temporary:
        directory = Path(temporary) / "bundle"
        directory.mkdir()
        with ExitStack() as files:
            bundle = Bundle(directory, files)
            manifest = populate(bundle)
            manifest["tables"] = bundle.tables()
            manifest["objects"] = sorted(bundle.objects, key=lambda obj: obj["key"])
        (directory / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8",
        )
        directory.rename(output)
    return manifest
