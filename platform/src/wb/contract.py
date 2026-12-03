import argparse
from collections.abc import Iterator
from hashlib import sha256
from importlib.resources import files
import json
from pathlib import Path
import re
import sys
import tomllib

from jsonschema import Draft202012Validator, FormatChecker, ValidationError
from referencing import Registry
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012
from ruamel.yaml import YAML, YAMLError
from ruamel.yaml.tokens import AliasToken
import tzdata


OPENAPI = Path("contract/openapi.yaml")
COVERAGE = Path("contract/coverage.yaml")
TIME_ZONES = Path("contract/time-zones.txt")
TOOLCHAIN = Path("platform/toolchain.lock.toml")
NGINX_PROBLEMS = Path("contract/nginx-problems")
BEHAVIOUR = Path("contract/behaviour.md")
DOCUMENT_URI = "urn:web-benchmark:openapi"
HTTP_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
CATEGORIES = {"positive", "validation", "isolation"}


class ContractError(ValueError):
    pass


def add_commands(commands: argparse._SubParsersAction) -> None:
    contract = commands.add_parser("contract", help="Work with the shared API contract")
    actions = contract.add_subparsers(dest="action", required=True)
    for action, help_text, handler in (
        ("pin", "Print the OpenAPI file version and SHA-256 as JSON", print_pin),
        ("validate", "Lint the OpenAPI document and compliance coverage map", validate),
    ):
        parser = actions.add_parser(action, help=help_text)
        parser.add_argument(
            "--root", type=Path, default=Path.cwd(), help="Repository root (default: current directory)"
        )
        parser.set_defaults(run=handler)


def load_yaml(path: Path, raw: bytes) -> dict:
    yaml = YAML(typ="safe", pure=True)
    try:
        source = raw.decode("utf-8")
        if any(isinstance(token, AliasToken) for token in yaml.scan(source)):
            raise ContractError(f"{path}: YAML aliases are unsupported")
        document = yaml.load(source)
    except (UnicodeError, YAMLError) as error:
        raise ContractError(f"{path}: {error}") from error
    if not isinstance(document, dict):
        raise ContractError(f"{path}: expected a mapping")
    return document


def contract_version(spec: dict) -> str:
    info = spec.get("info")
    version = info.get("version") if isinstance(info, dict) else None
    if not isinstance(version, str) or not re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", version):
        raise ContractError(f"{OPENAPI}: info.version must be a major.minor.patch version")
    return version


def pinned_files(root: Path) -> list[Path]:
    """Normative contract files covered by the pin, as sorted repository-relative paths."""
    problems = sorted((root / NGINX_PROBLEMS).glob("*.json"))
    if not problems:
        raise ContractError(f"{NGINX_PROBLEMS}: expected static problem bodies")
    return sorted([OPENAPI, BEHAVIOUR, TIME_ZONES, *(path.relative_to(root) for path in problems)],
                  key=lambda path: path.as_posix().encode())


def contract_digest(root: Path) -> str:
    """SHA-256 of a sha256sum-style listing of every normative contract file."""
    listing = b"".join(
        f"{sha256((root / path).read_bytes()).hexdigest()}  {path.as_posix()}\n".encode()
        for path in pinned_files(root)
    )
    return sha256(listing).hexdigest()


def print_pin(args: argparse.Namespace) -> int:
    try:
        raw = (args.root / OPENAPI).read_bytes()
        version = contract_version(load_yaml(OPENAPI, raw))
        digest = contract_digest(args.root)
    except (OSError, ContractError) as error:
        print(error, file=sys.stderr)
        return 1

    print(json.dumps({"version": version, "sha256": digest}))
    return 0


def mappings(value, pointer: str = "") -> Iterator[tuple[str, dict]]:
    if isinstance(value, dict):
        yield pointer, value
        for key, child in value.items():
            if not isinstance(key, str):
                raise ContractError(f"{OPENAPI}#{pointer}: mapping keys must be strings")
            escaped = key.replace("~", "~0").replace("/", "~1")
            yield from mappings(child, f"{pointer}/{escaped}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from mappings(child, f"{pointer}/{index}")


def check_references(spec: dict, registry: Registry) -> None:
    resolver = registry.resolver(DOCUMENT_URI)
    for pointer, node in mappings(spec):
        if node.keys() & {"$id", "$schema", "$dynamicRef", "$recursiveRef", "jsonSchemaDialect"}:
            raise ContractError(f"{OPENAPI}#{pointer}: use the default dialect and document reference scope")
        if "$ref" not in node:
            continue
        ref = node["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/"):
            raise ContractError(f"{OPENAPI}#{pointer}: expected a same-document JSON Pointer in $ref")
        try:
            resolver.lookup(ref)
        except Unresolvable as error:
            raise ContractError(f"{OPENAPI}#{pointer}: unresolved reference {ref}") from error


def check_time_zones(spec: dict, root: Path) -> set[str]:
    lock = tomllib.loads((root / TOOLCHAIN).read_text(encoding="utf-8"))
    release = lock.get("tzdata", {}).get("version")
    if spec.get("x-iana-tzdata") != release or tzdata.IANA_VERSION != release:
        raise ContractError(f"{OPENAPI}: IANA release must match {TOOLCHAIN} and the locked tzdata distribution")
    if spec.get("x-iana-time-zones") != TIME_ZONES.name:
        raise ContractError(f"{OPENAPI}: expected linked {TIME_ZONES}")

    # The locked wheel indexes the same default-build names as the IANA archive.
    zones = set(files("tzdata").joinpath("zones").read_text(encoding="utf-8").splitlines())
    zones.add("UTC")
    zones.discard("Factory")
    expected = ("\n".join(sorted(zones)) + "\n").encode("ascii")
    if (root / TIME_ZONES).read_bytes() != expected:
        raise ContractError(f"{TIME_ZONES}: inventory must match pinned IANA release {release}")
    return zones


def example_format_checker(zones: set[str]) -> FormatChecker:
    checker = FormatChecker()
    checker.checks("iana-time-zone")(
        lambda value: not isinstance(value, str) or value in zones
    )
    checker.checks("bigint-id")(
        lambda value: not isinstance(value, str)
        or (len(value), value) <= (19, "9223372036854775807")
    )
    checker.checks("attachment-filename")(
        lambda value: not isinstance(value, str) or len(value.encode("utf-8")) <= 255
    )
    checker.checks("bcrypt-password")(
        lambda value: not isinstance(value, str) or ("\0" not in value and len(value.encode("utf-8")) <= 72)
    )
    return checker


def check_examples(spec: dict, registry: Registry, root: Path, zones: set[str]) -> None:
    format_checker = example_format_checker(zones)

    def check(pointer: str, value, label: str) -> None:
        validator = Draft202012Validator(
            {"$ref": f"{DOCUMENT_URI}#{pointer}"}, registry=registry, format_checker=format_checker
        )
        try:
            validator.validate(value)
        except ValidationError as error:
            raise ContractError(f"{OPENAPI}#{pointer}: invalid example {label}: {error.message}") from error

    for pointer, node in mappings(spec):
        examples = node.get("examples")
        if isinstance(examples, list):
            for index, value in enumerate(examples):
                check(pointer, value, str(index))
        if "schema" not in node:
            continue
        if "example" in node:
            check(f"{pointer}/schema", node["example"], "example")
        if isinstance(examples, dict):
            for name, example in examples.items():
                if "value" in example:
                    check(f"{pointer}/schema", example["value"], name)

    resolver = registry.resolver(DOCUMENT_URI)
    ingress = spec.get("x-ingress-responses", {})
    if set(ingress) != {"400", "413", "502", "504"}:
        raise ContractError(f"{OPENAPI}: expected nginx responses for 400, 413, 502 and 504")
    for status, response in ingress.items():
        ref = response["$ref"]
        media = resolver.lookup(ref).contents["content"]["application/problem+json"]
        expected = f"nginx-problems/{status}.json"
        if media["examples"]["ingress"]["externalValue"] != expected:
            raise ContractError(f"{OPENAPI}: expected the nginx {status} example at {expected}")
        body = json.loads((root / OPENAPI.parent / expected).read_bytes())
        check(f"{ref[1:]}/content/application~1problem+json/schema", body, expected)


def operations(spec: dict) -> Iterator[tuple[str, str, dict]]:
    for route, path in spec["paths"].items():
        for method, operation in path.items():
            if method in HTTP_METHODS:
                yield route, method, operation


def check_coverage(spec: dict, coverage: dict) -> int:
    operation_ids = set()
    for route, method, operation in operations(spec):
        operation_id = operation.get("operationId")
        if not operation_id or not operation.get("x-permission"):
            raise ContractError(f"{OPENAPI}: {method.upper()} {route} needs an operationId and x-permission")
        operation_ids.add(operation_id)
        if operation_id not in coverage:
            raise ContractError(f"{COVERAGE}: missing operation {operation_id}")
        row = coverage[operation_id]
        if not isinstance(row, dict) or row.keys() != CATEGORIES:
            raise ContractError(f"{COVERAGE}: {operation_id} needs positive, validation and isolation categories")
        for category, cases in row.items():
            if not isinstance(cases, list) or not all(isinstance(case, str) and case.strip() for case in cases):
                raise ContractError(f"{COVERAGE}: {operation_id}.{category} must be a list of case descriptions")
            if category != "isolation" and not cases:
                raise ContractError(f"{COVERAGE}: {operation_id}.{category} needs at least one case")
        if operation.get("security", spec.get("security")) and "bearer" not in row["isolation"]:
            raise ContractError(f"{COVERAGE}: {operation_id}.isolation needs bearer coverage")
        if route.startswith("/organisations/{organisationId}") and "organisation_membership" not in row["isolation"]:
            raise ContractError(f"{COVERAGE}: {operation_id}.isolation needs organisation_membership coverage")
    if extra := coverage.keys() - operation_ids:
        raise ContractError(f"{COVERAGE}: unknown operation {min(map(str, extra))}")
    return len(operation_ids)


def validate(args: argparse.Namespace) -> int:
    from openapi_spec_validator import OpenAPIV31SpecValidator

    root = args.root
    try:
        spec = load_yaml(OPENAPI, (root / OPENAPI).read_bytes())
        contract_version(spec)
        if spec.get("openapi") != "3.1.2":
            raise ContractError(f"{OPENAPI}: expected OpenAPI 3.1.2")
        registry = Registry().with_resource(DOCUMENT_URI, DRAFT202012.create_resource(spec))
        check_references(spec, registry)
        try:
            OpenAPIV31SpecValidator(spec).validate()
        except ValidationError as error:
            path = "/".join(map(str, error.absolute_path))
            raise ContractError(f"{OPENAPI}#/{path}: {error.message}") from error
        if spec.get("externalDocs", {}).get("url") != "behaviour.md" or not (root / "contract/behaviour.md").is_file():
            raise ContractError(f"{OPENAPI}: expected linked contract/behaviour.md")
        zones = check_time_zones(spec, root)
        coverage = load_yaml(COVERAGE, (root / COVERAGE).read_bytes())
        count = check_coverage(spec, coverage)
        check_examples(spec, registry, root, zones)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(error, file=sys.stderr)
        return 1

    print(f"Validated OpenAPI 3.1.2, nginx problems and coverage for {count} business operations.")
    return 0
