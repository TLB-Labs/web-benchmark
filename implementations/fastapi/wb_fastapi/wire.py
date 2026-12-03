from collections.abc import Callable
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import unquote, unquote_to_bytes

from fastapi import Depends, Request
from pydantic import BaseModel, ValidationError

from .problems import FieldError, Problem


BIGINT_MAX = 2**63 - 1
INTEGER_MAX = 2**31 - 1
ID = re.compile(r"[1-9][0-9]{0,18}")
UNSIGNED = re.compile(r"0|[1-9][0-9]*")
JSON_TYPE = re.compile(r'application/json(?:\s*;\s*charset\s*=\s*(?:utf-8|"utf-8"))?', re.ASCII | re.I)
ENCODED_SLASH = re.compile(rb"%2f", re.I)
BAD_ESCAPE = re.compile(rb"%(?![0-9a-fA-F]{2})")
ERROR_CODES = {
    "missing": "required",
    "extra_forbidden": "unknown_field",
    "literal_error": "invalid_value",
    "greater_than_equal": "out_of_range",
    "less_than_equal": "out_of_range",
    "too_short": "out_of_range",
}


def instant(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def path_id(value: str, name: str) -> int:
    if not ID.fullmatch(value):
        raise Problem("invalid_parameters", FieldError("path", name, "invalid_format"))
    identifier = int(value)
    if identifier > BIGINT_MAX:
        raise Problem("invalid_parameters", FieldError("path", name, "out_of_range"))
    return identifier


@dataclass(frozen=True)
class Parameter:
    parse: Callable[[str], int | str | bool]
    default: object = None
    required: bool = False


def query_integer(minimum: int, maximum: int):
    def parse(value: str) -> int:
        if not UNSIGNED.fullmatch(value):
            raise ValueError("invalid_format")
        if len(value) > len(str(maximum)) or not minimum <= int(value) <= maximum:
            raise ValueError("out_of_range")
        return int(value)

    return parse


def query_choice(*choices: str):
    def parse(value: str) -> str:
        if value not in choices:
            raise ValueError("invalid_value")
        return value

    return parse


def decode_query_component(raw: bytes) -> str:
    if BAD_ESCAPE.search(raw):
        raise ValueError
    return unquote_to_bytes(raw).decode("utf-8")


def query(request: Request, *, only_declared: bool = False, **schema: Parameter) -> dict:
    raw = request.scope["query_string"]
    values = {key: spec.default for key, spec in schema.items()}
    provided = set()
    errors = []
    for pair in raw.split(b"&") if raw else ():
        key, _, value = pair.partition(b"=")
        try:
            key = decode_query_component(key)
        except ValueError:
            if only_declared:
                continue
            raise Problem("malformed_request") from None
        if only_declared and key not in schema:
            continue
        try:
            value = decode_query_component(value.replace(b"+", b" "))
        except ValueError:
            raise Problem("malformed_request") from None
        if key in provided:
            errors.append(FieldError("query", key, "duplicate"))
        elif key not in schema:
            errors.append(FieldError("query", key, "unknown_field"))
        else:
            try:
                values[key] = schema[key].parse(value)
            except ValueError as error:
                errors.append(FieldError("query", key, str(error)))
        provided.add(key)
    for key, spec in schema.items():
        if spec.required and key not in provided:
            errors.append(FieldError("query", key, "required"))
    if errors:
        raise Problem("invalid_parameters", *errors)
    return values


PAGE_PARAMETERS = {
    "offset": Parameter(query_integer(0, INTEGER_MAX), default=0),
    "limit": Parameter(query_integer(1, 100), default=25),
}


def json_object(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def reject_constant(value: str):
    raise ValueError


def json_integer(value: str) -> int:
    # An arbitrarily long JSON integer remains structurally valid. This
    # sentinel exceeds the supported bounds of every integer field.
    digits = value.removeprefix("-")
    if len(digits) > 20:
        return -(10**20) if value.startswith("-") else 10**20
    return int(value)


def check_scalars(value):
    if isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, dict):
        for key, item in value.items():
            key.encode("utf-8")
            check_scalars(item)
    elif isinstance(value, list):
        for item in value:
            check_scalars(item)


@dataclass(frozen=True)
class JsonInput:
    content_types: list[str]
    content: bytes

    def check_media_type(self) -> None:
        if len(self.content_types) != 1 or not JSON_TYPE.fullmatch(self.content_types[0].strip()):
            raise Problem("unsupported_media_type")

    def decode(self):
        try:
            value = json.loads(
                self.content.decode("utf-8"), object_pairs_hook=json_object,
                parse_constant=reject_constant, parse_int=json_integer,
            )
            check_scalars(value)
        except (ValueError, RecursionError):
            raise Problem("malformed_request") from None
        return value

    def validate[Model: BaseModel](self, model: type[Model]) -> Model:
        self.check_media_type()
        return validate_object(model, self.decode())


def validate_object[Model: BaseModel](model: type[Model], value) -> Model:
    try:
        return model.model_validate(value)
    except ValidationError as error:
        fields = []
        for item in error.errors(include_input=False, include_context=False, include_url=False):
            code = item["type"]
            if code.endswith("_type"):
                code = "invalid_type"
            else:
                code = ERROR_CODES.get(code, code)
            pointer = "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in item["loc"])
            fields.append(FieldError("body", pointer, code))
        raise Problem("validation_failed", *fields) from None


async def read_json(request: Request) -> JsonInput:
    # Decode and validate only after the operation has checked permission.
    return JsonInput(request.headers.getlist("content-type"), await request.body())


Body = Annotated[JsonInput, Depends(read_json)]

class PathSegments:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        raw_path = scope.get("raw_path", b"")
        if scope["type"] == "http" and ENCODED_SLASH.search(raw_path):
            # Preserve encoded slashes inside a path parameter so the operation
            # can reject the invalid ID after authenticating.
            path = "/".join(
                unquote(segment.decode("ascii", errors="replace")).replace("/", "%2F")
                for segment in raw_path.split(b"/")
            )
            scope = {**scope, "path": path}
        await self.app(scope, receive, send)
