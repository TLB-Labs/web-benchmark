import json
import re
from urllib.parse import unquote_to_bytes

from rest_framework.exceptions import ErrorDetail, ValidationError
from rest_framework.fields import empty
from rest_framework.negotiation import DefaultContentNegotiation
from rest_framework.parsers import BaseParser
from rest_framework.serializers import Serializer
from rest_framework.settings import api_settings

from .problems import Problem, violation


JSON_MEDIA = re.compile(r'application/json(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*(?:utf-8|"utf-8"))?', re.IGNORECASE)
BAD_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")
UNSIGNED = re.compile(r"0|[1-9][0-9]*")
BIGINT_MAX = 9_223_372_036_854_775_807
INTEGER_MAX = 2_147_483_647
NON_FIELD_ERRORS = api_settings.NON_FIELD_ERRORS_KEY


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("Non-JSON constant")


def _json_integer(value):
    # Preserve the wire type and sign of integers beyond every supported bound.
    if len(value.removeprefix("-")) > 19:
        return -(BIGINT_MAX + 1) if value.startswith("-") else BIGINT_MAX + 1
    return int(value)


class StrictJSONParser(BaseParser):
    media_type = "application/json"

    def parse(self, stream, media_type=None, parser_context=None):
        try:
            data = json.loads(
                stream.read().decode("utf-8"),
                object_pairs_hook=_object, parse_constant=_reject_constant, parse_int=_json_integer,
            )
            # JSON's escaped lone surrogates can survive the decoder. Check
            # scalars even in unrecognised fields and nested objects.
            pending = [data]
            while pending:
                value = pending.pop()
                match value:
                    case str():
                        value.encode("utf-8")
                    case list():
                        pending.extend(value)
                    case dict():
                        pending.extend(value)
                        pending.extend(value.values())
        except (ValueError, RecursionError) as exc:
            raise Problem("malformed_request") from exc
        return data


class JSONNegotiation(DefaultContentNegotiation):
    def select_parser(self, request, parsers):
        if JSON_MEDIA.fullmatch(request.content_type.strip()):
            for parser in parsers:
                if parser.media_type == "application/json":
                    return parser
        return super().select_parser(request, parsers)

    def select_renderer(self, request, renderers, format_suffix=None):
        # This API always returns JSON or Problem Details.
        return renderers[0], renderers[0].media_type


class StrictSerializer(Serializer):
    def run_validation(self, data=empty):
        # DRF normally interprets a null object before to_internal_value.
        if data is not empty and not isinstance(data, dict):
            raise ValidationError({NON_FIELD_ERRORS: [ErrorDetail("Expected an object.", code="invalid_type")]})
        return super().run_validation(data)

    def to_internal_value(self, data):
        errors = {
            key: [ErrorDetail("Unknown field.", code="unknown_field")]
            for key in data.keys() - self.fields.keys()
        }
        try:
            validated = super().to_internal_value(data)
        except ValidationError as exc:
            errors.update(exc.detail)
        if errors:
            raise ValidationError(errors)
        return validated


def _validation_fields(detail, serializer, pointer=""):
    if isinstance(detail, dict):
        for key, child in detail.items():
            field = serializer.fields.get(key) if isinstance(serializer, Serializer) else None
            if key == NON_FIELD_ERRORS and field is None and not all(err.code == "unknown_field" for err in child):
                yield from _validation_fields(child, None, pointer)
            else:
                segment = str(key).replace("~", "~0").replace("/", "~1")
                yield from _validation_fields(child, field, f"{pointer}/{segment}")
    else:
        for error in detail:
            code = "invalid_type" if error.code == "null" else error.code
            yield violation("body", pointer, code)


def body(request, serializer_class, **kwargs):
    if not JSON_MEDIA.fullmatch(request.content_type.strip()):
        raise Problem("unsupported_media_type")
    if request.stream is None:
        raise Problem("malformed_request")
    serializer = serializer_class(data=request.data, **kwargs)
    if not serializer.is_valid():
        raise Problem("validation_failed", list(_validation_fields(serializer.errors, serializer)))
    return serializer.validated_data


def path_id(raw, name):
    if not re.fullmatch(r"[1-9][0-9]{0,18}", raw) or int(raw) > BIGINT_MAX:
        raise Problem("invalid_parameters", [violation("path", name, "invalid_format")])
    return int(raw)


def query_id(value, *, required=False):
    if value is None:
        if required:
            raise ValueError("required")
        return None
    if not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) > BIGINT_MAX:
        raise ValueError("invalid_format")
    return int(value)


def _decode_query(part):
    if BAD_ESCAPE.search(part):
        raise Problem("malformed_request")
    try:
        return unquote_to_bytes(part.replace("+", " ")).decode("utf-8")
    except UnicodeError as exc:
        raise Problem("malformed_request") from exc


def query(request, *, only=None, **rules):
    selected = only if only is not None else rules
    values = {}
    errors = []
    for parameter in request.META.get("QUERY_STRING", "").split("&"):
        if not parameter:
            continue
        name, _, value = parameter.partition("=")
        try:
            name = _decode_query(name)
        except Problem:
            if only is None:
                raise
            continue
        if only is not None and name not in selected:
            continue
        value = _decode_query(value)
        if name in values:
            errors.append(violation("query", name, "duplicate"))
        else:
            values[name] = value

    errors.extend(violation("query", name, "unknown_field") for name in values.keys() - selected.keys())
    parsed = {}
    for name, rule in selected.items():
        try:
            parsed[name] = rule(values.get(name))
        except ValueError as exc:
            errors.append(violation("query", name, str(exc)))
    if errors:
        raise Problem("invalid_parameters", errors)
    return parsed


def query_integer(minimum, maximum, *, default=None):
    def validate(value):
        if value is None:
            if default is None:
                raise ValueError("required")
            return default
        if not UNSIGNED.fullmatch(value):
            raise ValueError("invalid_format")
        if len(value) > len(str(maximum)) or not minimum <= int(value) <= maximum:
            raise ValueError("out_of_range")
        return int(value)

    return validate


def query_choice(choices):
    def validate(value):
        if value is not None and value not in choices:
            raise ValueError("invalid_value")
        return value

    return validate
