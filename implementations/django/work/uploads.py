import re
from uuid import uuid4

from django.core.exceptions import RequestDataTooBig, TooManyFieldsSent, TooManyFilesSent
from django.core.files.uploadhandler import TemporaryFileUploadHandler
from django.http.multipartparser import MultiPartParser as DjangoMultiPartParser, MultiPartParserError
from django.utils.http import parse_header_parameters
from rest_framework.parsers import BaseParser, DataAndFiles

from benchmark.problems import Problem, violation
from benchmark.wire import query_id


MAX_FILE_BYTES = 10_000_000
INVALID_FILENAME = re.compile(r"[/\\\x00-\x1f\x7f-\x9f]")
SIGNATURES = {b"%PDF-": "application/pdf", b"\xff\xd8\xff": "image/jpeg", b"\x89PNG\r\n\x1a\n": "image/png"}
TEXT_TYPES = {"text/plain", "text/csv"}


def invalid_part(part, code):
    return Problem("validation_failed", [violation("multipart", part, code)])


class BoundedTemporaryFileUploadHandler(TemporaryFileUploadHandler):
    def receive_data_chunk(self, raw_data, start):
        if start + len(raw_data) > MAX_FILE_BYTES:
            self.file.close()
            raise Problem("attachment_too_large")
        return super().receive_data_chunk(raw_data, start)


class MultipartBoundaryStream:
    """Map MIME delimiter lines to a private token for Django's parser."""

    def __init__(self, stream, boundary, private_boundary):
        self.stream = stream
        self.private_marker = b"--" + private_boundary
        # Django #37413: its streaming search also finds a bare marker
        # embedded in file bytes. Only register line-anchored delimiters.
        self.marker = re.compile(rb"(?<=\r\n)--" + re.escape(boundary) + rb"(?P<close>--)?(?=[ \t]*\r\n)")
        self.final_marker = re.compile(rb"(?<=\r\n)--" + re.escape(boundary) + rb"--[ \t]*\Z")
        self.lookahead = len(boundary) + 1024
        self.prefix = b"\r\n"
        self.tail = b""
        self.output = bytearray()
        self.eof = False
        self.complete = False

    def read(self, size):
        while len(self.output) < size and not self.eof:
            self.feed(self.stream.read(64 * 1024))
        chunk = bytes(self.output[:size])
        del self.output[:size]
        return chunk

    def feed(self, chunk):
        self.eof = not chunk
        if self.complete:
            return  # Drain the epilogue without giving it to the parser.
        data = self.prefix + self.tail + chunk
        cursor = len(self.prefix)
        cutoff = len(data) if self.eof else max(cursor, len(data) - self.lookahead)
        for match in self.marker.finditer(data, cursor):
            if match.start() >= cutoff:
                break
            self.output.extend(data[cursor:match.start()])
            self.output.extend(self.private_marker)
            cursor = match.end()
            if match["close"]:
                self.output.extend(b"--\r\n")
                self.complete = True
                return
        if self.eof and (match := self.final_marker.search(data, cursor)) is not None:
            self.output.extend(data[cursor:match.start()])
            self.output.extend(self.private_marker + b"--")
            self.complete = True
            return
        cutoff = max(cutoff, cursor)
        self.output.extend(data[cursor:cutoff])
        self.prefix = data[cutoff - 2:cutoff]
        self.tail = data[cutoff:]


class AttachmentMultipart(DjangoMultiPartParser):
    def sanitize_file_name(self, file_name):
        # The parser receives a byte-preserving encoding so we can reject
        # invalid UTF-8 fields. Restore UTF-8 before its usual sanitisation.
        file_name = file_name.encode("latin-1").decode("utf-8")
        sanitized = super().sanitize_file_name(file_name)
        basename = file_name.replace("\\", "/").rsplit("/", 1)[-1]
        if sanitized is None or INVALID_FILENAME.search(basename):
            raise invalid_part("file", "invalid_format")
        if len(sanitized.encode("utf-8")) > 255:
            raise invalid_part("file", "out_of_range")
        return sanitized


class AttachmentParser(BaseParser):
    media_type = "multipart/form-data"

    def parse(self, stream, media_type=None, parser_context=None):
        request = parser_context["request"]
        _, params = parse_header_parameters(media_type)
        boundary = params.get("boundary")
        if not boundary or not DjangoMultiPartParser.boundary_re.fullmatch(boundary):
            raise Problem("malformed_request")

        private_boundary = uuid4().hex
        source = MultipartBoundaryStream(stream, boundary.encode("ascii"), private_boundary.encode("ascii"))
        meta = request.META | {"CONTENT_TYPE": f"multipart/form-data; boundary={private_boundary}"}
        handler = BoundedTemporaryFileUploadHandler(request)
        try:
            fields, files = AttachmentMultipart(
                meta, source, [handler], encoding="latin-1",
            ).parse()
        except Exception as exc:
            if hasattr(handler, "file"):
                handler.file.close()
            if isinstance(exc, (MultiPartParserError, UnicodeError, RequestDataTooBig, TooManyFieldsSent, TooManyFilesSent)):
                raise Problem("malformed_request") from exc
            raise

        if not source.complete:
            for _, uploads in files.lists():
                for upload in uploads:
                    upload.close()
            raise Problem("malformed_request")
        return DataAndFiles(fields, files)


def attachment_parts(request, parent_types):
    if parse_header_parameters(request.content_type)[0] != "multipart/form-data":
        raise Problem("unsupported_media_type")
    if request.stream is None:
        raise Problem("malformed_request")

    fields = request.data
    files = request.FILES
    problems = []
    if fields.keys() - {"parentType", "parentId", "file"}:
        problems.extend(violation("multipart", name, "unknown_field")
                        for name in fields.keys() - {"parentType", "parentId", "file"})
    for name in ("parentType", "parentId", "file"):
        parts = fields.getlist(name)
        if len(parts) > 1:
            problems.append(violation("multipart", name, "duplicate"))
        elif not parts or (name == "file") != (name in files):
            problems.append(violation("multipart", name, "required"))
    if problems:
        raise Problem("validation_failed", problems)

    try:
        kind = fields["parentType"].encode("latin-1").decode("utf-8")
        parent_id = fields["parentId"].encode("latin-1").decode("utf-8")
    except UnicodeError as exc:
        raise Problem("malformed_request") from exc
    if kind not in parent_types:
        raise invalid_part("parentType", "invalid_value")
    try:
        parent_id = query_id(parent_id, required=True)
    except ValueError as exc:
        raise invalid_part("parentId", str(exc)) from exc

    file = files["file"]
    if not file.size:
        raise invalid_part("file", "out_of_range")
    media_type = file.content_type.lower()
    params = file.content_type_extra
    if params and not (media_type in TEXT_TYPES and set(params) == {"charset"} and params["charset"].lower() == b"utf-8"):
        raise Problem("unsupported_media_type")
    prefix = file.read(8)
    file.seek(0)
    signature = next((media for magic, media in SIGNATURES.items() if prefix.startswith(magic)), None)
    if media_type != signature and (signature is not None or media_type not in TEXT_TYPES):
        raise Problem("unsupported_media_type")
    return kind, parent_id, file, media_type
