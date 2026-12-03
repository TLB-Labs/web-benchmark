from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, IncompleteRead
import json
from time import monotonic
from urllib.parse import quote

from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012

from wb.contract import (
    COVERAGE, DOCUMENT_URI, OPENAPI, check_references, check_time_zones,
    example_format_checker, load_yaml, operations,
)

PROBLEMS = "https://tlb-labs.github.io/web-benchmark/problems/"


class ComplianceFailure(AssertionError):
    """A diagnostic that is safe to show in test output and evidence."""


def require(condition, message):
    # Callers use static messages so pytest never includes live bodies or credentials.
    if not condition:
        raise ComplianceFailure(message)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def invalid_constant(_):
    raise ValueError("non-JSON numeric constant")


def decode_json(body):
    try:
        return json.loads(body.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=invalid_constant)
    except (ValueError, UnicodeError):
        raise ComplianceFailure("Response body must be strict UTF-8 JSON") from None


@dataclass(frozen=True)
class Reply:
    status: int
    headers: tuple
    body: bytes
    complete: bool = True

    def header(self, name):
        values = [value for key, value in self.headers if key.lower() == name.lower()]
        require(len(values) <= 1, f"Response repeats {name}")
        return values[0] if values else None


class Contract:
    def __init__(self, root):
        self.spec = load_yaml(OPENAPI, (root / OPENAPI).read_bytes())
        self.operations = {
            node["operationId"]: (method.upper(), path, node)
            for path, method, node in operations(self.spec)
        }
        self.coverage = load_yaml(COVERAGE, (root / COVERAGE).read_bytes())
        self.registry = Registry().with_resource(DOCUMENT_URI, DRAFT202012.create_resource(self.spec))
        check_references(self.spec, self.registry)
        self.format_checker = example_format_checker(check_time_zones(self.spec, root))

    def dereference(self, node, pointer):
        while "$ref" in node:
            pointer = node["$ref"]
            node = self.registry.resolver(DOCUMENT_URI).lookup(pointer).contents
        return node, pointer

    def check_schema(self, value, pointer):
        validator = Draft202012Validator(
            {"$ref": f"{DOCUMENT_URI}{pointer}"},
            registry=self.registry, format_checker=self.format_checker,
        )
        error = next(validator.iter_errors(value), None)
        if error is not None:
            keyword = error.validator or "schema"
            # The instance path can contain input keys. The schema path is repository data.
            schema_path = "/".join(map(str, error.absolute_schema_path))
            raise ComplianceFailure(f"Response violates {keyword} at {pointer}/{schema_path}") from None

    def validate_response(self, operation, reply):
        _, path, node = self.operations[operation]
        code = str(reply.status)
        require(code in node["responses"], f"{operation} returned undocumented status {code}")
        path_pointer = path.replace("~", "~0").replace("/", "~1")
        response, pointer = self.dereference(
            node["responses"][code],
            f"#/paths/{path_pointer}/{self.operations[operation][0].lower()}/responses/{code}",
        )
        headers = response.get("headers", {})
        conditional_location = headers.get("Location", {}).get("$ref") == "#/components/headers/ConditionalLocation"
        if conditional_location and not reply.body:
            self.check_empty(reply)
            require(reply.header("Location") is None, "A bodyless create has no Location")
            return None

        for name, declaration in headers.items():
            header, location = self.dereference(declaration, f"{pointer}/headers/{name}")
            value = reply.header(name)
            if header.get("required") or (name == "Location" and conditional_location):
                require(value is not None, f"{operation} response must include {name}")
            if value is not None:
                self.check_schema(value, f"{location}/schema")

        media_type = reply.header("Content-Type")
        content = response.get("content", {})
        if not content:
            self.check_empty(reply)
            return None
        require(media_type is not None, f"{operation} must return a Content-Type")
        media, _, parameters = media_type.lower().partition(";")
        media = media.strip()
        declared_media = media if media in content else f"{media}; {parameters.strip()}"
        require(declared_media in content, f"{operation} returned an undocumented media type")
        media_pointer = declared_media.replace("/", "~1")
        if media in {"application/json", "application/problem+json"}:
            require(parameters.strip() in {"", "charset=utf-8", 'charset="utf-8"'}, "Expected UTF-8 JSON")
            decoded = decode_json(reply.body)
            schema_pointer = f"{pointer}/content/{media_pointer}/schema"
            self.check_schema(decoded, schema_pointer)
            if media == "application/problem+json":
                require(decoded["status"] == reply.status, "Problem status must match HTTP status")
                order = [(error["location"], error["code"], error["pointer"]) for error in decoded.get("errors", [])]
                require(order == sorted(order), "Problem errors must be in canonical order")
            return decoded
        if "schema" in content[declared_media]:
            self.check_schema(reply.body.decode("utf-8"), f"{pointer}/content/{media_pointer}/schema")
        return reply.body

    @staticmethod
    def check_empty(reply):
        require(not reply.body and reply.header("Content-Type") is None, "Expected a bodyless response")


class Api:
    """Use the same loopback nginx interface for every entry and every case."""

    def __init__(self, contract, evidence):
        self.contract = contract
        self.evidence = evidence

    def operation(
        self, operation, expected, *, path=None, query=None, token=None,
        authorisation=None, payload=None, raw=None, media=None, extra_headers=None, allow_incomplete=False,
    ):
        method, template, _ = self.contract.operations[operation]
        path = template.format(**{name: quote(str(value), safe="") for name, value in (path or {}).items()})
        target = path if query is None else f"{path}?{query}"
        headers = {"Accept": "application/json, application/problem+json"} | (extra_headers or {})
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if authorisation is not None:
            headers["Authorization"] = authorisation
        if payload is not None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if raw is not None:
            headers["Content-Type"] = media or "application/json"
        reply = self.request(operation, method, target, expected, raw, headers, allow_incomplete=allow_incomplete)
        decoded = self.contract.validate_response(operation, reply)
        statuses = (expected,) if isinstance(expected, int) else expected
        require(reply.status in statuses, f"{operation} expected status {expected}, got {reply.status}")
        return decoded, reply

    def probe(self, name):
        reply = self.request(name, "GET", f"/_bench/{name}", 204)
        self.contract.check_empty(reply)
        require(reply.status == 204, f"{name} must return 204")

    def request(self, operation, method, target, expected, body=None, headers=None, *, allow_incomplete=False):
        start = monotonic()
        connection = HTTPConnection("127.0.0.1", 18080, timeout=8)
        try:
            connection.request(method, target, body, headers or {})
            response = connection.getresponse()
            try:
                reply = Reply(response.status, tuple(response.getheaders()), response.read())
            except IncompleteRead as error:
                if not allow_incomplete:
                    raise
                reply = Reply(response.status, tuple(response.getheaders()), error.partial, complete=False)
        except (HTTPException, OSError, ValueError):
            raise ComplianceFailure(f"Could not complete the nginx request for {operation}") from None
        finally:
            connection.close()
        self.evidence["http"].append({
            "operation": operation, "expectedStatus": expected, "actualStatus": reply.status,
            "durationMs": round((monotonic() - start) * 1000, 3),
        })
        return reply
