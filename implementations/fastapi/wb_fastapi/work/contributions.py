from dataclasses import dataclass
import re
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Request, Response
from pydantic import BeforeValidator
from sqlalchemy.orm import joinedload
from sqlmodel import Session, select

from ..clock import utc_now
from ..db import Database
from ..directory.auth import Access, OrganisationAccess
from ..directory.commands import append_activity, check_version, lock_access, touch
from ..directory.repository import page
from ..directory.resources import page_resource, record_fields, versioned_fields
from ..directory.routes import ORGANISATION
from ..directory.schemas import Input, Version, string_value
from ..jobs.broker import FILE_DELETIONS, enqueue
from ..jobs.notifications import NotificationBatch
from ..models import Membership, User
from ..problems import Problem
from ..storage import STORAGE_ERRORS, put_object, stream_object
from ..wire import Body, INTEGER_MAX, PAGE_PARAMETERS, Parameter, path_id, query, query_choice, query_integer
from . import repository as repo
from .commands import require_active_project
from .models import Attachment, Comment, FINAL_ORDERS, Task, UNFINISHED_TASKS, WorkOrder
from .resources import membership_reference
from .routes import query_id, visible_create
from .schemas import RecordId, Text4000
from .uploads import PARENT_TYPES, Upload


router = APIRouter(prefix=ORGANISATION)
COMMENT_PARENTS = ("work_order", "task")
PARENT_TYPES_BY_MODEL = {Comment: COMMENT_PARENTS, Attachment: PARENT_TYPES}
COMMENT_AUTHOR = joinedload(Comment.author).joinedload(Membership.user).load_only(User.name)
ATTACHMENT_UPLOADER = joinedload(Attachment.uploader).joinedload(Membership.user).load_only(User.name)
FALLBACK_CHARACTERS = re.compile(r"[^A-Za-z0-9 ._-]")


class CommentParent(Input):
    type: Annotated[Literal["work_order", "task"], BeforeValidator(string_value)]
    id: RecordId


class CommentCreate(Input):
    parent: CommentParent
    body: Text4000


class CommentPatch(Input):
    version: Version
    body: Text4000


@dataclass(frozen=True)
class Parent:
    kind: str
    identifier: int
    project_id: int
    order: WorkOrder | None = None
    task: Task | None = None

    def reference(self):
        return {"type": self.kind, "id": str(self.identifier)}

    def ancestry(self):
        return {
            "parent_type": self.kind, "parent_id": self.identifier,
            "work_order_id": self.order.id if self.order else None,
        }

    def require_writable(self, db: Session, access: Access):
        require_active_project(repo.project(db, access, self.project_id))
        if self.order is not None and self.order.state in FINAL_ORDERS:
            raise Problem("lifecycle_conflict")


def resolve_parent(db: Session, access: Access, kind: str, identifier: int, *, lock=False) -> Parent:
    if kind == "project":
        project = repo.project(db, access, identifier, lock=lock)
        return Parent(kind, identifier, project.id)
    if kind == "task" and lock:
        task, order = repo.task_with_locked_order(db, access, identifier)
    else:
        task = repo.task(db, access, identifier) if kind == "task" else None
        order = repo.order(db, access, task.work_order_id if task else identifier, lock=lock)
    return Parent(kind, identifier, order.project_id, order, task)


def resolve_target(db: Session, access: Access, model, identifier: int, *, lock=False):
    scoped = model.organisation_id == access.organisation_id
    record = repo.find(db, model, identifier, scoped)
    for kind in PARENT_TYPES_BY_MODEL[model]:
        parent_id = getattr(record, f"{kind}_id")
        if parent_id is not None:
            parent = resolve_parent(db, access, kind, parent_id, lock=lock)
            if lock:
                record = repo.find(db, model, identifier, scoped, lock=True)
            return record, parent
    raise Problem("not_found")


def comment_values(comment: Comment, parent: Parent):
    return {"parent": parent.reference(), "authorId": str(comment.author_membership_id)}


def comment_resource(comment: Comment, parent: Parent):
    return versioned_fields(comment) | {
        "parent": parent.reference(), "author": membership_reference(comment.author), "body": comment.body,
    }


def attachment_values(attachment: Attachment, parent: Parent):
    return {
        "parent": parent.reference(), "uploaderId": str(attachment.uploader_membership_id),
        "fileName": attachment.file_name, "mediaType": attachment.media_type, "sizeBytes": attachment.size_bytes,
    }


def attachment_resource(attachment: Attachment, parent: Parent):
    values = attachment_values(attachment, parent)
    del values["uploaderId"]
    return record_fields(attachment) | values | {"uploader": membership_reference(attachment.uploader)}


def list_on_parent(request, db, access, model, load, resource):
    parent_schema = {
        "parentType": Parameter(query_choice(*PARENT_TYPES_BY_MODEL[model]), required=True),
        "parentId": Parameter(query_id, required=True),
    }
    reference = query(request, only_declared=True, **parent_schema)
    parent = resolve_parent(db, access, reference["parentType"], reference["parentId"])
    parameters = query(request, **(PAGE_PARAMETERS | parent_schema))
    filters = (model.organisation_id == access.organisation_id,
               getattr(model, f"{parent.kind}_id") == parent.identifier)
    paging = {key: parameters[key] for key in PAGE_PARAMETERS}
    items, total = page(db, model, filters, **paging, load=(load,))
    return page_resource([resource(record, parent) for record in items], total, **paging)


@router.get("/comments", operation_id="listComments")
def list_comments(request: Request, db: Database, access: OrganisationAccess):
    return list_on_parent(request, db, access, Comment, COMMENT_AUTHOR, comment_resource)


@router.post("/comments", status_code=201, operation_id="createComment")
def create_comment(request: Request, response: Response, body: Body, db: Database, access: OrganisationAccess):
    _, access = lock_access(db, access, shared=True)
    access.require("contribute")
    query(request)
    data = body.validate(CommentCreate)
    parent = resolve_parent(db, access, data.parent.type, data.parent.id, lock=True)
    parent.require_writable(db, access)
    now = utc_now()
    comment = Comment(
        organisation_id=access.organisation_id, author_membership_id=access.membership_id, body=data.body,
        created_at=now, updated_at=now, **{f"{parent.kind}_id": parent.identifier},
    )
    db.add(comment)
    db.flush()
    append_activity(db, access, now, "comment", comment.id, "created",
                    after=comment_values(comment, parent), **parent.ancestry())
    recipients = [parent.order.owner_membership_id]
    if parent.task is not None:
        recipients.append(parent.task.assignee_membership_id)
    else:
        recipients.extend(db.exec(select(Task.assignee_membership_id).where(
            *repo.order_tasks(parent.order), Task.state.in_(UNFINISHED_TASKS),
        ).distinct()))
    notifications = NotificationBatch()
    notifications.add("comment_added", recipients, parent.order, task=parent.task, comment=comment)
    detail = comment_resource(comment, parent)
    notifications.commit(db, access, now)
    return visible_create(response, access, "comments", comment.id, detail)


@router.patch("/comments/{commentId}", operation_id="updateComment")
def update_comment(commentId: str, request: Request, body: Body, db: Database, access: OrganisationAccess):
    _, access = lock_access(db, access, shared=True)
    comment, parent = resolve_target(db, access, Comment, path_id(commentId, "commentId"), lock=True)
    if comment.author_membership_id != access.membership_id:
        raise Problem("forbidden")
    access.require("contribute")
    query(request)
    data = body.validate(CommentPatch)
    check_version(comment, data.version)
    parent.require_writable(db, access)
    if comment.body != data.body:
        now = utc_now()
        comment.body = data.body
        touch(comment, now)
        append_activity(db, access, now, "comment", comment.id, "updated",
                        redact_changes=True, **parent.ancestry())
    detail = comment_resource(comment, parent)
    db.commit()
    return detail


@router.delete("/comments/{commentId}", status_code=204, operation_id="deleteComment")
def delete_comment(commentId: str, request: Request, db: Database, access: OrganisationAccess):
    _, access = lock_access(db, access, shared=True)
    comment, parent = resolve_target(db, access, Comment, path_id(commentId, "commentId"), lock=True)
    if comment.author_membership_id != access.membership_id:
        access.require("manage_work_orders")
    parameters = query(request, version=Parameter(query_integer(1, INTEGER_MAX), required=True))
    check_version(comment, parameters["version"])
    parent.require_writable(db, access)
    append_activity(db, access, utc_now(), "comment", comment.id, "deleted",
                    before=comment_values(comment, parent), **parent.ancestry())
    db.delete(comment)
    db.commit()
    return Response(status_code=204)


@router.get("/attachments", operation_id="listAttachments")
def list_attachments(request: Request, db: Database, access: OrganisationAccess):
    return list_on_parent(request, db, access, Attachment, ATTACHMENT_UPLOADER, attachment_resource)


@router.post("/attachments", status_code=201, operation_id="createAttachment")
def create_attachment(response: Response, upload: Upload, db: Database, access: OrganisationAccess):
    parent = resolve_parent(db, access, upload.kind, upload.parent_id)
    parent.require_writable(db, access)
    db.rollback()
    key = f"attachments/{access.organisation_id}/{uuid4()}"
    file = upload.file
    try:
        put_object(key, file.file, file.size, upload.media_type)
    except STORAGE_ERRORS:
        raise Problem("service_unavailable") from None

    _, access = lock_access(db, access, shared=True)
    access.require("contribute")
    parent = resolve_parent(db, access, upload.kind, upload.parent_id, lock=True)
    parent.require_writable(db, access)
    now = utc_now()
    attachment = Attachment(
        organisation_id=access.organisation_id, uploader_membership_id=access.membership_id,
        file_name=file.filename, media_type=upload.media_type, size_bytes=file.size, object_key=key,
        created_at=now, updated_at=now, **{f"{parent.kind}_id": parent.identifier},
    )
    db.add(attachment)
    db.flush()
    append_activity(db, access, now, "attachment", attachment.id, "created",
                    after=attachment_values(attachment, parent), **parent.ancestry())
    detail = attachment_resource(attachment, parent)
    db.commit()
    return visible_create(response, access, "attachments", attachment.id, detail)


@router.get("/attachments/{attachmentId}", operation_id="downloadAttachment")
def download_attachment(attachmentId: str, request: Request, db: Database, access: OrganisationAccess):
    attachment, _ = resolve_target(db, access, Attachment, path_id(attachmentId, "attachmentId"))
    query(request)
    fallback = FALLBACK_CHARACTERS.sub("_", attachment.file_name)
    if fallback.strip(" ") in {"", ".", ".."}:
        fallback = "attachment"
    extended = quote(attachment.file_name, safe="!#$&+-.^_`|~")
    disposition = f"""attachment; filename="{fallback}"; filename*=UTF-8''{extended}"""
    return stream_object(attachment.object_key, attachment.media_type, disposition, expected_size=attachment.size_bytes)


@router.delete("/attachments/{attachmentId}", status_code=204, operation_id="deleteAttachment")
def delete_attachment(attachmentId: str, request: Request, db: Database, access: OrganisationAccess):
    _, access = lock_access(db, access, shared=True)
    attachment, parent = resolve_target(db, access, Attachment, path_id(attachmentId, "attachmentId"), lock=True)
    if attachment.uploader_membership_id != access.membership_id:
        access.require("manage_work_orders")
    query(request)
    parent.require_writable(db, access)
    append_activity(db, access, utc_now(), "attachment", attachment.id, "deleted",
                    before=attachment_values(attachment, parent), **parent.ancestry())
    db.delete(attachment)
    db.commit()
    enqueue(FILE_DELETIONS, attachment.object_key)
    return Response(status_code=204)
