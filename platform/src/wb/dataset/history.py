from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from uuid import UUID

from wb.dataset.model import OVERDUE_STATES, REFERENCE, Stream, round_value, wire_time
from wb.dataset.objects import content

SYSTEMS = ("fire doors", "distribution panel", "pump controls", "lighting", "air filters", "water valves")
VISITS = ("Inspect", "Service", "Replace", "Test")
TASKS = ("Check access", "Inspect fittings", "Record measurements", "Test circuit", "Verify seals",
         "Photograph repair", "Clean work area")
PRIORITIES = ("low", "normal", "normal", "normal", "high", "urgent")


@dataclass
class Record:
    id: int
    created: datetime
    values: dict
    version: int = 1
    updated: datetime = field(init=False)

    def __post_init__(self):
        self.updated = self.created

    def touch(self, instant):
        self.version += 1
        self.updated = instant

    def change(self, instant, changes):
        before = {key: self.values[key] for key in changes}
        if any(before[key] == value for key, value in changes.items()):
            raise ValueError("expected every recorded change to be effective")
        self.values.update(changes)
        self.touch(instant)
        return before

    def name_reference(self):
        return {"id": str(self.id), "name": self.values["name"]}


def reference(kind, record_id):
    return {"type": kind, "id": str(record_id)}


def activity(sink, org, actor, instant, action, kind, record_id, before, after, *, parent=None, work_order=None):
    parent_type, parent_id = parent or (None, None)
    sink.row(
        "activity_records", sink.next_id("activity_records"), org, actor, action, kind, record_id,
        parent_type, parent_id, work_order, instant, before, after, instant, instant,
    )


class CountRows:
    """Dry-run sink for sizing discretionary history without buffering any rows."""

    def __init__(self):
        self.activity = 0

    def next_id(self, table):
        return 0

    def row(self, table, *columns):
        self.activity += table == "activity_records"


@dataclass
class OrderPlan:
    id: int
    number: int
    lifecycle: str
    created: datetime
    project: int = 0
    task_count: int = 0
    assignments: int = 0
    comments: int = 1
    edits: int = 0
    due: date | None = None
    attachment: tuple | None = None
    in_progress_stock: str | None = None
    historical_assignee: int | None = None

    @property
    def assignment_capacity(self):
        if self.lifecycle in ("cancel_draft", "cancel_approved"):
            return 0
        if self.lifecycle == "cancel_in_progress":
            return self.task_count - 1
        return self.task_count


class WorkHistory:
    def __init__(self, scale, sink, org, plan):
        self.sink = sink
        self.org = org
        self.plan = plan
        self.project = org.projects[plan.project]
        self.technicians = org.roles["Technician"]
        self.owner = org.roles["Manager"][(plan.number - 1) % len(org.roles["Manager"])]
        signers = org.signers
        self.dispatcher = signers[(signers.index(self.owner) + 1) % len(signers)]

        self.terms = Stream(scale, org.id, f"work-order/{plan.number}")
        self.commands = Stream(scale, org.id, f"notifications/{plan.number}")
        self.files = Stream(scale, org.id, f"attachment/{plan.number}")
        self.instant = plan.created
        system = self.terms.choice(SYSTEMS)
        self.order = Record(plan.id, self.instant, {
            "number": plan.number, "projectId": str(self.project.id),
            "title": f"{self.terms.choice(VISITS)} {system} at site {self.project.id}",
            "description": f"Scheduled field service visit for {system}. Confirm site access on arrival.",
            "priority": self.terms.choice(PRIORITIES), "dueDate": plan.due.isoformat() if plan.due else None,
            "ownerId": str(self.owner), "state": "draft", "lastReason": None, "closedAt": None,
        })
        self.tasks = []
        self.approved_at = None
        self.closed_at = None

    def tick(self):
        self.instant += timedelta(milliseconds=1)

    def log(self, actor, action, kind, record_id, before, after, parent=None):
        order_id = self.order.id if kind == "work_order" or parent and parent[0] != "project" else None
        activity(self.sink, self.org.id, actor, self.instant, action, kind, record_id, before, after,
                 parent=parent, work_order=order_id)

    def order_change(self, actor, action, **changes):
        before = self.order.change(self.instant, changes)
        self.log(actor, action, "work_order", self.order.id, before, changes, ("project", self.project.id))

    def task_change(self, task, actor, action, **changes):
        before = task.change(self.instant, changes)
        self.log(actor, action, "task", task.id, before, changes, ("work_order", self.order.id))

    def notify(self, actor, recipients, event, kind, record_id, task=None):
        if isinstance(self.sink, CountRows):
            return
        command = UUID(bytes=self.commands.digest()[:16], version=4)
        for recipient in sorted(set(recipients) - {actor}):
            identity = self.sink.next_id("notifications")
            read_at = REFERENCE if identity <= self.org.read_through else None
            self.sink.row(
                "notifications", identity, self.org.id, command, recipient, "membership", actor,
                None, self.instant, read_at, self.instant, read_at or self.instant,
            )
            self.sink.row(
                "notification_events", self.sink.next_id("notification_events"), self.org.id, identity,
                1, event, kind, record_id, self.plan.number, self.order.values["title"],
                task.values["title"] if task else None, self.instant, self.instant,
            )

    def create_tasks(self):
        for index in range(self.plan.task_count):
            self.tick()
            task = Record(self.sink.next_id("tasks") + index, self.instant, {
                "workOrderId": str(self.order.id), "title": TASKS[index], "description": None,
                "position": index + 1, "estimatedMinutes": 15 + self.terms.below(226),
                "hourlyRateMinor": str(2250 + self.terms.below(14_000)), "actualMinutes": None,
                "assigneeId": None, "scheduledStart": None, "scheduledEnd": None,
                "lastReason": None, "state": "to_do",
            })
            self.tasks.append(task)
            self.log(self.owner, "created", "task", task.id, None, task.values, ("work_order", self.order.id))
            self.order.touch(self.instant)

    def add_comments(self):
        for index in range(self.plan.comments):
            task = self.tasks[-1] if (self.plan.number + index) % 2 else None
            parent = ("task", task.id) if task else ("work_order", self.order.id)
            self.tick()
            actor = self.dispatcher if index == 0 and self.plan.lifecycle == "draft" else self.owner
            identity = self.sink.next_id("comments")
            body = self.terms.choice((
                "Site contact confirmed access.\nRecord the readings after the visit.",
                "Spare parts are available in the workshop.",
                "Please check in with the site contact before starting work.",
            ))
            self.sink.row(
                "comments", identity, self.org.id, actor, None if task else self.order.id,
                task.id if task else None, body, 1, self.instant, self.instant,
            )
            self.log(actor, "created", "comment", identity, None, {
                "authorId": str(actor), "parent": reference(*parent),
            }, parent)
            self.notify(actor, (self.owner,), "comment_added", "comment", identity, task)

    def add_attachment(self):
        self.tick()
        parent_type, size, extension, media_type = self.plan.attachment
        project_id = self.project.id if parent_type == "project" else None
        work_id = self.order.id if parent_type == "work_order" else None
        task_id = self.tasks[0].id if parent_type == "task" else None
        identity = self.sink.next_id("attachments")
        label = f"WO-{self.org.id:04d}-{self.plan.number:06d}"
        name = f"{label}.{extension}"
        key = f"attachments/{identity:08d}/{name}"
        if not isinstance(self.sink, CountRows):
            self.sink.object(key, content(extension, label, size, self.files), media_type)
        self.sink.row(
            "attachments", identity, self.org.id, self.owner, project_id, work_id, task_id,
            key, name, media_type, size, self.instant, self.instant,
        )
        parent = (parent_type, project_id or work_id or task_id)
        self.log(self.owner, "created", "attachment", identity, None, {
            "parent": reference(*parent), "uploaderId": str(self.owner), "fileName": name,
            "mediaType": media_type, "sizeBytes": size,
        }, parent)

    def assign_tasks(self):
        primary = (self.plan.number - 1) % len(self.technicians)
        for index, task in enumerate(self.tasks[:self.plan.assignments]):
            self.tick()
            split = 1 if self.plan.number % 7 == 0 and index > 0 else 0
            assignee = self.plan.historical_assignee or self.technicians[(primary + split) % len(self.technicians)]
            changes = {"assigneeId": str(assignee)}
            if self.plan.lifecycle in OVERDUE_STATES and (self.plan.number + index) % 3:
                start = REFERENCE + timedelta(minutes=((self.plan.number - 1) * 7 + index) * 30)
                changes.update(scheduledStart=wire_time(start), scheduledEnd=wire_time(start + timedelta(minutes=30)))
            self.task_change(task, self.owner, "updated", **changes)
            self.order.touch(self.instant)
            self.notify(self.owner, (assignee,), "task_assigned", "task", task.id, task)

    def approve(self):
        self.tick()
        self.approved_at = self.instant
        self.order_change(self.dispatcher, "approved", state="approved")
        self.notify(self.dispatcher, (self.owner,), "work_order_approved", "work_order", self.order.id)

    def start(self, task):
        self.tick()
        assignee = int(task.values["assigneeId"])
        self.task_change(task, assignee, "started", state="in_progress")
        if self.order.values["state"] == "approved":
            self.order_change(assignee, "started", state="in_progress")
        else:
            self.order.touch(self.instant)

    def finish(self, task):
        self.tick()
        assignee = int(task.values["assigneeId"])
        self.task_change(task, assignee, "finished", state="done", actualMinutes=10 + self.terms.below(266))
        self.order.touch(self.instant)

    def progress(self):
        lifecycle = self.plan.lifecycle
        self.start(self.tasks[0])
        if lifecycle == "in_progress" and self.plan.in_progress_stock != "complete":
            if self.plan.in_progress_stock == "unblock" or (
                self.plan.in_progress_stock is None and self.plan.number % 4 == 0
            ):
                self.tick()
                self.task_change(self.tasks[0], self.owner, "blocked", state="blocked", lastReason="Awaiting site access.")
                self.order.touch(self.instant)
            return
        for task in self.tasks[:self.plan.assignments]:
            if task is not self.tasks[0]:
                self.start(task)
            self.finish(task)
        if lifecycle == "cancel_in_progress":
            return
        for task in self.tasks[self.plan.assignments:]:
            self.tick()
            self.task_change(task, self.owner, "cancelled", state="cancelled", lastReason="Outside the agreed scope.")
            self.order.touch(self.instant)
        if lifecycle == "in_progress":
            return
        self.tick()
        self.order_change(self.owner, "completed", state="completed")
        self.notify(self.owner, self.org.signers, "work_order_completed", "work_order", self.order.id)
        if lifecycle == "closed":
            self.tick()
            self.closed_at = self.instant
            self.order_change(self.owner, "signed_off", state="closed", closedAt=wire_time(self.instant))

    def cancel(self):
        self.tick()
        reason = "Site visit cancelled by the customer."
        actor = self.dispatcher if self.plan.lifecycle == "cancel_draft" else self.owner
        self.order_change(actor, "cancelled", state="cancelled", lastReason=reason)
        for task in self.tasks[self.plan.assignments:]:
            self.task_change(task, actor, "cancelled", state="cancelled", lastReason=reason)
        self.notify(actor, (self.owner,), "work_order_cancelled", "work_order", self.order.id)

    def run(self):
        self.log(self.owner, "created", "work_order", self.order.id, None, self.order.values,
                 ("project", self.project.id))
        for edit in range(self.plan.edits):
            self.tick()
            self.order_change(self.owner, "updated", description=(
                f"Visit revision {edit + 1}. {self.terms.choice(VISITS)} {self.terms.choice(SYSTEMS)}. "
                "Check access with the site contact and record any follow-up work."
            ))
        self.create_tasks()
        self.add_comments()
        if self.plan.attachment:
            self.add_attachment()
        self.assign_tasks()
        lifecycle = self.plan.lifecycle
        if lifecycle not in ("draft", "cancel_draft"):
            self.approve()
        if lifecycle in ("in_progress", "completed", "closed", "cancel_in_progress"):
            self.progress()
        if lifecycle.startswith("cancel_"):
            self.cancel()
        self.write_rows()

    def write_rows(self):
        order, values = self.order, self.order.values
        self.sink.row(
            "work_orders", order.id, self.org.id, self.project.id, self.owner, self.plan.number,
            values["title"], values["description"], values["priority"], self.plan.due, values["state"],
            values["lastReason"], self.approved_at, self.closed_at, order.version, order.created, order.updated,
        )
        for task in self.tasks:
            item = task.values
            self.sink.row(
                "tasks", task.id, self.org.id, order.id, item["assigneeId"], item["title"], item["description"],
                item["position"], item["estimatedMinutes"], item["actualMinutes"], item["hourlyRateMinor"],
                *(datetime.fromisoformat(item[key]) if item[key] else None for key in ("scheduledStart", "scheduledEnd")),
                item["state"], item["lastReason"],
                task.version, task.created, task.updated,
            )

    def detail(self):
        values = self.order.values
        project = self.project.name_reference()
        project["customer"] = self.org.customers[int(self.project.values["customerId"])].name_reference()
        kept = [task.values for task in self.tasks if task.values["state"] != "cancelled"]
        done = [task for task in kept if task["state"] == "done"]
        previews = []
        for task in self.tasks:
            item = task.values
            assignee = self.org.membership_reference(int(item["assigneeId"])) if item["assigneeId"] else None
            previews.append({"id": str(task.id), "title": item["title"], "position": item["position"],
                             "state": item["state"], "assignee": assignee})
        return {
            "id": str(self.order.id), "number": self.plan.number, "title": values["title"],
            "state": values["state"], "priority": values["priority"], "dueDate": values["dueDate"],
            "overdue": values["state"] in OVERDUE_STATES and self.plan.due < self.org.local_date,
            "createdAt": wire_time(self.order.created), "updatedAt": wire_time(self.order.updated),
            "version": self.order.version, "owner": self.org.membership_reference(self.owner),
            "project": project, "description": values["description"], "lastReason": values["lastReason"],
            "closedAt": values["closedAt"], "progressPercent": 100 * len(done) // len(kept) if kept else 0,
            "estimatedValueMinor": str(sum(round_value(t["estimatedMinutes"], int(t["hourlyRateMinor"])) for t in kept)),
            "actualValueMinor": str(sum(round_value(t["actualMinutes"], int(t["hourlyRateMinor"])) for t in done)),
            "taskPreview": previews,
        }
