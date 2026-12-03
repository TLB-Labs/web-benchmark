import re

from django.core.exceptions import RequestDataTooBig, TooManyFieldsSent, TooManyFilesSent
from django.core.files.uploadhandler import TemporaryFileUploadHandler
from django.utils.http import parse_header_parameters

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

    def upload_interrupted(self):
        super().upload_interrupted()
        raise Problem("malformed_request")


def attachment_parts(request, parent_types):
    if parse_header_parameters(request.content_type)[0] != "multipart/form-data":
        raise Problem("unsupported_media_type")
    if request.stream is None:
        raise Problem("malformed_request")

    try:
        fields = request.data
    except (RequestDataTooBig, TooManyFieldsSent, TooManyFilesSent) as exc:
        raise Problem("malformed_request") from exc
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

    kind = fields["parentType"]
    parent_id = fields["parentId"]
    # Both fields are ASCII identifiers. Treat Django's decoding replacement
    # character in either identifier as malformed request data.
    if "\ufffd" in kind or "\ufffd" in parent_id:
        raise Problem("malformed_request")
    if kind not in parent_types:
        raise invalid_part("parentType", "invalid_value")
    try:
        parent_id = query_id(parent_id, required=True)
    except ValueError as exc:
        raise invalid_part("parentId", str(exc)) from exc

    file = files["file"]
    if not file.size or not 1 <= len(file.name.encode("utf-8")) <= 255:
        raise invalid_part("file", "out_of_range")
    if file.name in {".", ".."} or INVALID_FILENAME.search(file.name):
        raise invalid_part("file", "invalid_format")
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
