import re
from contextlib import aclosing
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from python_multipart.multipart import parse_options_header
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from ..db import Database
from ..directory.auth import OrganisationAccess
from ..directory.schemas import CONTROLS
from ..problems import FieldError, Problem
from ..wire import query
from .routes import query_id


MAX_FILE_BYTES = 10_000_000
PARTS = {"parentType", "parentId", "file"}
PARENT_TYPES = ("project", "work_order", "task")
SIGNATURES = {b"%PDF-": "application/pdf", b"\xff\xd8\xff": "image/jpeg", b"\x89PNG\r\n\x1a\n": "image/png"}
TEXT_TYPES = {"text/plain", "text/csv"}
TEXT_MEDIA = re.compile(r'text/(?:plain|csv)(?:\s*;\s*charset\s*=\s*(?:utf-8|"utf-8"))?', re.I | re.ASCII)


class CompleteMultipartParser(MultiPartParser):
    """Require python-multipart's end-of-message callback before accepting the form."""

    def __init__(self, headers, stream):
        self.complete = False
        super().__init__(headers, self.require_complete(stream), max_fields=8, max_files=2, max_part_size=4096)

    def on_end(self):
        self.complete = True
        super().on_end()

    async def require_complete(self, stream):
        async for chunk in stream:
            yield chunk
        if not self.complete:
            raise MultiPartException("The closing delimiter is missing.")


@dataclass(frozen=True)
class AttachmentInput:
    kind: str
    parent_id: int
    file: UploadFile
    media_type: str


def invalid_part(part, code):
    return Problem("validation_failed", FieldError("multipart", part, code))


def validate_parts(form):
    errors = [FieldError("multipart", name, "unknown_field") for name in form.keys() - PARTS]
    for name in PARTS:
        items = form.getlist(name)
        if len(items) > 1:
            errors.append(FieldError("multipart", name, "duplicate"))
        elif not items or isinstance(items[0], UploadFile) != (name == "file"):
            errors.append(FieldError("multipart", name, "required"))
    if errors:
        raise Problem("validation_failed", *errors)
    kind, parent_id, file = form["parentType"], form["parentId"], form["file"]
    if kind not in PARENT_TYPES:
        raise invalid_part("parentType", "invalid_value")
    try:
        parent_id = query_id(parent_id)
    except ValueError as exc:
        raise invalid_part("parentId", str(exc)) from None
    name = file.filename
    if not 1 <= len(name.encode("utf-8")) <= 255 or not file.size:
        raise invalid_part("file", "out_of_range")
    if name in {".", ".."} or "/" in name or "\\" in name or CONTROLS.search(name):
        raise invalid_part("file", "invalid_format")
    if file.size > MAX_FILE_BYTES:
        raise Problem("attachment_too_large")
    return kind, parent_id, file


async def media_type(file: UploadFile) -> str:
    declarations = file.headers.getlist("content-type")
    if len(declarations) != 1:
        raise Problem("unsupported_media_type")
    declaration = declarations[0].strip()
    media = declaration.partition(";")[0].strip().lower()
    prefix = await file.read(8)
    await file.seek(0)
    signature = next((kind for magic, kind in SIGNATURES.items() if prefix.startswith(magic)), None)
    if signature:
        if declaration.lower() != signature:
            raise Problem("unsupported_media_type")
    elif media not in TEXT_TYPES or not TEXT_MEDIA.fullmatch(declaration):
        raise Problem("unsupported_media_type")
    return media


def authorise_upload(access: OrganisationAccess, db: Database) -> None:
    access.require("contribute")
    db.rollback()  # Access contains values only. Return the connection before reading from the client.


async def parse_attachment(request: Request, _: Annotated[None, Depends(authorise_upload)]):
    query(request)
    declarations = request.headers.getlist("content-type")
    if len(declarations) != 1 or parse_options_header(declarations[0])[0] != b"multipart/form-data":
        raise Problem("unsupported_media_type")
    async with aclosing(request.stream()) as stream:
        parser = CompleteMultipartParser(request.headers, stream)
        try:
            form = await parser.parse()
        except MultiPartException:
            raise Problem("malformed_request") from None
        try:
            kind, identifier, file = validate_parts(form)
            yield AttachmentInput(kind, identifier, file, await media_type(file))
        finally:
            await form.close()


Upload = Annotated[AttachmentInput, Depends(parse_attachment, scope="function")]
