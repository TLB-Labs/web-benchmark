from benchmark.problems import Problem
from directory.activity import append_activity
from directory.queries import visible
from jobs.tasks import delete_file

from .models import FINAL_WORK_ORDER_STATES, Comment, Project, Task
from .queries import visible_projects, visible_tasks, visible_work_orders


COMMENT_PARENTS = ("work_order", "task")
ATTACHMENT_PARENTS = ("project", *COMMENT_PARENTS)


def parent_row(actor, kind, parent_id):
    match kind:
        case "project":
            rows = visible_projects(actor).select_related("customer")
        case "work_order":
            rows = visible_work_orders(actor).select_related("project__customer")
        case "task":
            rows = visible_tasks(actor).select_related("work_order__project__customer")
    return visible(rows.filter(pk=parent_id))


def order_for(parent):
    return parent.work_order if isinstance(parent, Task) else parent


def require_writable(parent):
    order = None if isinstance(parent, Project) else order_for(parent)
    project = order.project if order is not None else parent
    if project.state == "archived" or project.customer.state == "archived" or (
        order is not None and order.state in FINAL_WORK_ORDER_STATES
    ):
        raise Problem("lifecycle_conflict")


def parent_ref(record):
    types = COMMENT_PARENTS if isinstance(record, Comment) else ATTACHMENT_PARENTS
    for kind in types:
        parent_id = getattr(record, kind + "_id")
        if parent_id is not None:
            return {"type": kind, "id": str(parent_id)}
    raise ValueError("Contribution has no parent")


def member_ref(member):
    return {"id": str(member.id), "name": member.user.name if member.user_id else None}


def record_contribution(actor, record, parent, action, at):
    reference = parent_ref(record)
    kind = "comment" if isinstance(record, Comment) else "attachment"
    values = {"parent": reference}
    if kind == "comment":
        values["authorId"] = str(record.author_membership_id)
    else:
        values.update(uploaderId=str(record.uploader_membership_id), fileName=record.file_name,
                      mediaType=record.media_type, sizeBytes=record.size_bytes)
    append_activity(
        actor, kind, record.id, action, at,
        parent_type=reference["type"], parent_id=parent.id,
        work_order_id=None if isinstance(parent, Project) else order_for(parent).id,
        before=values if action == "deleted" else {} if action == "updated" else None,
        after=values if action == "created" else {} if action == "updated" else None,
    )


def remove_attachment(actor, attachment, parent, at):
    record_contribution(actor, attachment, parent, "deleted", at)
    key = attachment.object_key
    attachment.delete()
    delete_file.delay_on_commit(key)
