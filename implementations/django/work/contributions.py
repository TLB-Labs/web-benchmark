import re
from urllib.parse import quote
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from django.db import transaction
from django.utils.timezone import now
from rest_framework import serializers
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from benchmark.problems import Problem
from benchmark.storage import put_object, stream_object
from benchmark.wire import INTEGER_MAX, StrictSerializer, body, path_id, query, query_id, query_integer
from directory.permissions import OrganisationAccess, require_grant
from directory.queries import active_actor, lock_organisation, visible
from directory.serializers import ChoiceField, IdField, RecordRepresentation, VersionedRepresentation, VersionField
from directory.services import check_version, update_record
from directory.views import WorkWriteView
from jobs.notifications import NotificationBatch

from .contribution_records import (
    ATTACHMENT_PARENTS, COMMENT_PARENTS, member_ref, order_for, parent_ref, parent_row,
    record_contribution, remove_attachment, require_writable,
)
from .models import UNFINISHED_TASK_STATES, Attachment, Comment, Task
from .queries import CREATION_ORDER, order_tasks, page, page_parameters
from .serializers import MultilineField
from .uploads import BoundedTemporaryFileUploadHandler, attachment_parts


class ParentInput(StrictSerializer):
    type = ChoiceField(COMMENT_PARENTS)
    id = IdField()


class CommentCreate(StrictSerializer):
    parent = ParentInput()
    body = MultilineField(4000)


class CommentPatch(StrictSerializer):
    version = VersionField()
    body = MultilineField(4000)


class CommentRepresentation(VersionedRepresentation):
    parent = serializers.SerializerMethodField()
    author = serializers.SerializerMethodField()
    body = serializers.CharField()

    def get_parent(self, record):
        return parent_ref(record)

    def get_author(self, record):
        return member_ref(record.author_membership)


class AttachmentRepresentation(RecordRepresentation):
    parent = serializers.SerializerMethodField()
    uploader = serializers.SerializerMethodField()
    fileName = serializers.CharField(source="file_name")
    mediaType = serializers.CharField(source="media_type")
    sizeBytes = serializers.IntegerField(source="size_bytes")

    def get_parent(self, record):
        return parent_ref(record)

    def get_uploader(self, record):
        return member_ref(record.uploader_membership)


class ContributionAccess(OrganisationAccess):
    def has_permission(self, request, view):
        super().has_permission(request, view)
        if view.path_parameter not in view.kwargs:
            return True
        target_id = path_id(view.kwargs[view.path_parameter], view.path_parameter)
        view.target = visible(view.rows().filter(pk=target_id))
        reference = parent_ref(view.target)
        write = request.method in view.organisation_lock_methods
        view.parent = parent_row(view.actor, reference["type"], int(reference["id"]), for_write=write)
        if write:
            view.target = visible(view.rows().filter(pk=target_id))
        author = getattr(view.target, view.member_column + "_id") == view.actor.id
        if request.method == "PATCH" and (not author or "contribute" not in view.actor.permission_names):
            raise Problem("forbidden")
        if request.method == "DELETE" and not (author or "manage_work_orders" in view.actor.permission_names):
            raise Problem("forbidden")
        return True


class ContributionView(WorkWriteView):
    permission_classes = [IsAuthenticated, ContributionAccess]

    def rows(self):
        member = self.member_column
        return self.model.objects.filter(organisation_id=self.actor.organisation_id).select_related(
            f"{member}__user",
        ).defer(f"{member}__user__password_hash")

    def list_parent(self, request):
        def parent_type(value):
            if value is None:
                raise ValueError("required")
            if value not in self.parent_types:
                raise ValueError("invalid_value")
            return value

        parent_rules = {"parentType": parent_type, "parentId": lambda value: query_id(value, required=True)}
        parent_params = query(request, only=parent_rules)
        kind = parent_params["parentType"]
        parent_id = parent_params["parentId"]
        parent_row(self.actor, kind, parent_id)
        params = page_parameters(request, **parent_rules)
        rows = self.rows().filter(**{kind + "_id": parent_id})
        return Response(page(rows.order_by(*CREATION_ORDER), params, self.representation))

    def created(self, record):
        location = f"/organisations/{self.actor.organisation_id}/{record._meta.db_table}/{record.id}"
        return Response(self.representation(record).data, status=201, headers={"Location": location})


class Comments(ContributionView):
    model = Comment
    member_column = "author_membership"
    path_parameter = "commentId"
    parent_types = COMMENT_PARENTS
    representation = CommentRepresentation
    write_grant = "contribute"

    def get(self, request, **kwargs):
        return self.list_parent(request)

    def post(self, request, **kwargs):
        query(request)
        data = body(request, CommentCreate)
        kind = data["parent"]["type"]
        parent = parent_row(self.actor, kind, data["parent"]["id"], for_write=True)
        require_writable(parent)
        at = now()
        comment = Comment.objects.create(
            organisation_id=self.actor.organisation_id, author_membership=self.actor,
            body=data["body"], created_at=at, updated_at=at, **{kind + "_id": parent.id},
        )
        record_contribution(self.actor, comment, parent, "created", at)
        order = order_for(parent)
        task = parent if isinstance(parent, Task) else None
        assignees = [task.assignee_membership_id] if task is not None else order_tasks(order).filter(
            state__in=UNFINISHED_TASK_STATES,
        ).values_list("assignee_membership_id", flat=True).distinct()
        batch = NotificationBatch(self.actor, at)
        batch.add("comment_added", "comment", comment.id, [order.owner_membership_id, *assignees], order, task)
        batch.enqueue()
        return self.created(comment)


class CommentDetail(Comments):
    write_grant = None
    http_method_names = ["patch", "delete", "options"]

    def patch(self, request, **kwargs):
        query(request)
        data = body(request, CommentPatch)
        check_version(self.target, data["version"])
        require_writable(self.parent)
        at = now()
        if update_record(self.target, at, body=data["body"]):
            record_contribution(self.actor, self.target, self.parent, "updated", at)
        return Response(self.representation(self.target).data)

    def delete(self, request, **kwargs):
        params = query(request, version=query_integer(1, INTEGER_MAX))
        check_version(self.target, params["version"])
        require_writable(self.parent)
        record_contribution(self.actor, self.target, self.parent, "deleted", now())
        self.target.delete()
        return Response(status=204)


class Attachments(ContributionView):
    model = Attachment
    member_column = "uploader_membership"
    path_parameter = "attachmentId"
    parent_types = ATTACHMENT_PARENTS
    representation = AttachmentRepresentation
    write_grant = "contribute"
    organisation_lock_methods = ()
    transaction_methods = ("GET", "HEAD")
    parser_classes = [MultiPartParser]

    def setup(self, request, *args, **kwargs):
        super().setup(request, *args, **kwargs)
        if request.method == "POST":
            request.upload_handlers = [BoundedTemporaryFileUploadHandler(request)]

    def get(self, request, **kwargs):
        return self.list_parent(request)

    def post(self, request, **kwargs):
        query(request)
        kind, parent_id, file, media_type = attachment_parts(request, self.parent_types)
        require_writable(parent_row(self.actor, kind, parent_id))
        key = f"attachments/{self.actor.organisation_id}/{uuid4()}"
        try:
            put_object(key, file.file, file.size, media_type)
        except (BotoCoreError, ClientError) as exc:
            raise Problem("service_unavailable") from exc

        with transaction.atomic():
            organisation_id = self.actor.organisation_id
            lock_organisation(organisation_id, shared=True)
            self.actor = active_actor(organisation_id, request.user.id)
            require_grant(self.actor, "contribute")
            parent = parent_row(self.actor, kind, parent_id, for_write=True)
            require_writable(parent)
            at = now()
            record = Attachment.objects.create(
                organisation_id=organisation_id, uploader_membership=self.actor, object_key=key, file_name=file.name,
                media_type=media_type, size_bytes=file.size, created_at=at, updated_at=at, **{kind + "_id": parent_id},
            )
            record_contribution(self.actor, record, parent, "created", at)
            return self.created(record)


class AttachmentDetail(Attachments):
    write_grant = None
    organisation_lock_methods = ("DELETE",)
    transaction_methods = ("GET", "HEAD", "DELETE")
    http_method_names = ["get", "head", "delete", "options"]

    def get(self, request, **kwargs):
        query(request)
        name = self.target.file_name
        fallback = re.sub(r"[^A-Za-z0-9 ._-]", "_", name)
        if fallback.strip(" ") in {"", ".", ".."}:
            fallback = "attachment"
        escaped = quote(name, safe="!#$&+-.^_`|~")
        disposition = f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{escaped}'
        return stream_object(self.target.object_key, self.target.media_type, disposition, expected_size=self.target.size_bytes)

    def delete(self, request, **kwargs):
        query(request)
        require_writable(self.parent)
        remove_attachment(self.actor, self.target, self.parent, now())
        return Response(status=204)
