import argparse
from collections.abc import Iterator
from importlib.resources import files
import json
from math import isfinite
from pathlib import Path
import stat
import sys

from jsonschema import Draft202012Validator, FormatChecker, ValidationError
from ruamel.yaml import YAML, YAMLError
from ruamel.yaml.constructor import DuplicateKeyError
from ruamel.yaml.tokens import AliasToken

from wb.tuning.protocol import registration_errors


def add_commands(commands: argparse._SubParsersAction) -> None:
    manifest = commands.add_parser("manifest", help="Work with entry manifests")
    actions = manifest.add_subparsers(dest="action", required=True)
    validate = actions.add_parser("validate", help="Validate every entry manifest in the checkout")
    validate.add_argument(
        "--root", type=Path, default=Path.cwd(), help="Repository root (default: current directory)"
    )
    validate.set_defaults(run=validate_manifests)


def validate_manifests(args: argparse.Namespace) -> int:
    root = args.root.resolve()
    implementations = root / "implementations"
    if implementations.is_symlink() or not implementations.is_dir():
        print("implementations: expected a directory under the repository root", file=sys.stderr)
        return 1

    validator = entry_validator()

    errors: list[str] = []

    def walk_error(error: OSError) -> None:
        relative_path = Path(error.filename).relative_to(root)
        errors.append(f"{relative_path}: {error.strerror}")

    manifests = sorted(
        directory / "entry.yaml"
        for directory, _, names in implementations.walk(on_error=walk_error)
        if "entry.yaml" in names
    )
    for manifest in manifests:
        relative_path = manifest.relative_to(root)
        errors.extend(
            f"{relative_path}: {message}"
            for message in manifest_errors(manifest, relative_path, validator)
        )

    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        print(
            f"Validation failed with {len(errors)} error(s) across {len(manifests)} manifest(s).",
            file=sys.stderr,
        )
        return 1
    print(f"Validated {len(manifests)} entry manifest(s).")
    return 0


def entry_validator() -> Draft202012Validator:
    schema = files("wb").joinpath("schemas", "entry-v1.schema.json").read_text(encoding="utf-8")
    return Draft202012Validator(json.loads(schema), format_checker=FormatChecker())


def load_entry(manifest: Path):
    try:
        if not stat.S_ISREG(manifest.lstat().st_mode):
            raise ValueError("expected a regular manifest file")
        content = manifest.read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(f"cannot read manifest: {error.strerror}") from None
    except UnicodeError:
        raise ValueError("manifest must be UTF-8") from None

    try:
        for token in YAML(typ="safe", pure=True).scan(content):
            if isinstance(token, AliasToken):
                break
        else:
            return YAML(typ="safe", pure=True).load(content)
    except DuplicateKeyError as error:
        raise ValueError(f"{yaml_location(error)}duplicate YAML mapping key") from None
    except YAMLError as error:
        raise ValueError(f"{yaml_location(error)}invalid YAML manifest") from None
    except (RecursionError, ValueError):
        raise ValueError("YAML manifest exceeds the parser limits") from None
    raise ValueError(f"line {token.start_mark.line + 1}: YAML aliases are not supported")


def canonical_entry_path(relative_path: Path) -> bool:
    parts = relative_path.parts
    return len(parts) == 5 and parts[0] == "implementations" and parts[2] == "entries" and parts[4] == "entry.yaml"


def manifest_errors(
    manifest: Path, relative_path: Path, validator: Draft202012Validator
) -> Iterator[str]:
    if not canonical_entry_path(relative_path):
        yield "expected implementations/<implementation-id>/entries/<entry-id>/entry.yaml"
    try:
        entry = load_entry(manifest)
    except ValueError as error:
        yield str(error)
        return
    yield from entry_errors(entry, relative_path, validator)


def entry_errors(entry, relative_path: Path, validator: Draft202012Validator) -> Iterator[str]:
    value_errors = list(json_value_errors(entry, ()))
    if value_errors:
        yield from value_errors
        return

    errors = sorted(validator.iter_errors(entry), key=lambda error: pointer(error.absolute_path))
    for error in errors:
        yield f"{pointer(error.absolute_path)}: {schema_message(error)}"

    if isinstance(entry, dict):
        if canonical_entry_path(relative_path):
            for field, expected in (("implementation", relative_path.parts[1]), ("id", relative_path.parts[3])):
                if isinstance(entry.get(field), str) and entry[field] != expected:
                    yield f"/{field}: expected {expected!r} from the manifest path"
        yield from reference_errors(entry)
        if not errors:
            yield from tuning_errors(entry)


def yaml_location(error: YAMLError) -> str:
    mark = getattr(error, "problem_mark", None)
    return f"line {mark.line + 1}, column {mark.column + 1}: " if mark else ""


def pointer(path) -> str:
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in path) or "(root)"


def json_value_errors(value, path: tuple[str | int, ...]) -> Iterator[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield from json_value_errors(item, (*path, key))
            else:
                yield f"{pointer(path)}: YAML mapping keys must be strings"
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from json_value_errors(item, (*path, index))
    elif value is not None and (
        not isinstance(value, (str, int, bool, float))
        or (isinstance(value, float) and not isfinite(value))
    ):
        yield f"{pointer(path)}: expected a JSON value (quote YAML dates and other plain strings as needed)"


def schema_message(error: ValidationError) -> str:
    # Keep manifest values out of diagnostics. An invalid setting can contain a credential.
    match error.validator:
        case "required" | "additionalProperties":
            return error.message
        case "const":
            return f"expected {error.validator_value!r}"
        case "enum":
            return f"expected one of {error.validator_value!r}"
        case "type":
            return f"expected type {error.validator_value!r}"
        case "format":
            return f"expected format {error.validator_value!r}"
        case "pattern":
            return f"expected a string matching {error.validator_value!r}"
        case "maximum" | "minimum" | "maxItems" | "minItems" | "maxLength" | "minLength" | "minProperties":
            return f"{error.validator} is {error.validator_value}"
        case "uniqueItems":
            return "expected unique items"
        case _:
            return f"does not satisfy schema constraint {error.validator!r}"


def mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def reference_errors(entry: dict) -> Iterator[str]:
    processes = mapping(entry.get("processes"))
    images = entry.get("images")
    web = mapping(processes.get("web"))
    workers = processes.get("workers")
    nginx = mapping(processes.get("nginx"))
    protocol = web.get("protocol")
    template = nginx.get("template")
    if protocol in ("http", "fastcgi") and template in ("http", "fastcgi") and protocol != template:
        yield "/processes/nginx/template: must match the web protocol"

    commands = [
        ("/processes/web", web, "web"),
        ("/queue/inspect", mapping(mapping(entry.get("queue")).get("inspect")), None),
        ("/bookkeeping/command", mapping(mapping(entry.get("bookkeeping")).get("command")), None),
    ]
    commands.extend(
        (pointer(("processes", "workers", name)), mapping(worker), "worker")
        for name, worker in mapping(workers).items()
    )
    if isinstance(images, dict):
        for path, command, role in commands:
            name = command.get("image")
            if not isinstance(name, str):
                continue
            if name not in images or name == "nginx":
                yield f"{path}/image: expected a declared application image"
            elif role is not None:
                roles = mapping(images[name]).get("roles")
                if isinstance(roles, list) and role not in roles:
                    yield f"{path}/image: declared image must have the {role!r} role"

    if isinstance(workers, dict):
        environment = mapping(entry.get("environment"))
        if entry.get("queue") is None:
            if workers:
                yield "/processes/workers: must be empty when queue is null"
            if mapping(environment.get("queueInspect")) != {"bindings": [], "settings": {}}:
                yield "/environment/queueInspect: must have no bindings or settings when queue is null"
        elif not workers:
            yield "/processes/workers: declare a worker for the queue"
        yield from worker_key_errors(workers, environment.get("workers"), ("environment", "workers"))
        resources = mapping(mapping(entry.get("resources")).get("idiomatic-production"))
        for allocation, resource in resources.items():
            yield from worker_key_errors(
                workers,
                mapping(resource).get("workerReplicas"),
                ("resources", "idiomatic-production", allocation, "workerReplicas"),
            )


def worker_key_errors(workers: dict, settings, path: tuple[str, ...]) -> Iterator[str]:
    if isinstance(settings, dict):
        for name in sorted(workers.keys() - settings.keys()):
            yield f"{pointer((*path, name))}: missing settings for declared worker"
        for name in sorted(settings.keys() - workers.keys()):
            yield f"{pointer((*path, name))}: no such worker in processes.workers"

def tuning_errors(entry):
    def references(environment):
        return {setting["value"] for setting in environment["settings"].values() if setting["kind"] == "frozen"}

    environment = entry["environment"]
    runtime = references(environment["web"])
    for worker in environment["workers"].values():
        runtime |= references(worker)
    preparation = references(environment["bookkeeping"]) | references(environment["queueInspect"])
    profile = "idiomatic-production"
    for allocation, registration in entry["tuning"][profile].items():
        resources = entry["resources"][profile][allocation]
        fixed = resources["fixedSettings"].keys()
        prefix = f"/tuning/{profile}/{allocation}"
        declared = registration["knobs"].keys() | fixed
        if registration["frozen"]:
            declared |= registration["frozen"]["values"].keys()
        for key in sorted((runtime | preparation) - declared):
            yield f"{prefix}: frozen reference {key!r} has no value"
        for error in registration_errors(registration, runtime, preparation, fixed):
            yield f"{prefix}: {error}"
