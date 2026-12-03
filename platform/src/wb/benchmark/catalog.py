"""Indexed workload inputs from the canonical, hash-sealed COPY bundle."""

from collections import defaultdict
from datetime import datetime
import json
import re

from wb.dataset.model import REFERENCE, SCALES, round_value, zone
from wb.runtime.services import digest_file


# Canonical COPY projections. Column offsets are zero based and come from
# schema/migrations/0001_canonical.sql.
LAYOUT = {
    "organisations": "id:i name zone@3",
    "roles": "id:i organisation:i name",
    "memberships": "id:i organisation:i user:i role@4:i state",
    "customers": "id:i organisation:i name state@8",
    "projects": "id:i organisation:i customer:i name budget@5:i state",
    "work_orders": "id:i organisation:i project:i owner:i number:i title priority@7 due state approved@11 closed version:i",
    "tasks": "id:i organisation:i order:i assignee:i title position@6:i minutes:i actual:i rate:i start end state reason version:i",
    "comments": "id:i organisation:i author:i order:i task:i",
    "attachments": "id:i organisation:i uploader:i project:i order:i task:i key filename media size:i",
    "notifications": "id:i organisation:i recipient@3:i read@8",
    "activity_records": "id:i organisation:i actor:i action kind record:i parent_kind parent:i order:i",
}

ESCAPES = re.compile(r"\\(.)")
ESCAPED = dict(zip("btnvfr\\", "\b\t\n\v\f\r\\", strict=True))


def parse_layout(layout):
    index = -1
    for field in layout.split():
        key, _, field_type = field.partition(":")
        name, _, explicit = key.partition("@")
        index = int(explicit) if explicit else index + 1
        yield name, index, int if field_type == "i" else unescape


def unescape(value):
    return ESCAPES.sub(lambda m: ESCAPED[m[1]], value) if "\\" in value else value


def rows(path, layout):
    fields = tuple(parse_layout(layout))
    split_after = fields[-1][1] + 1
    with path.open(encoding="utf-8") as source:
        for row in source:
            columns = row.rstrip("\n").split("\t", split_after)
            yield {name: convert(columns[index]) if columns[index] != r"\N" else None
                   for name, index, convert in fields}


def active(org, order):
    project = org.records["projects"][order["project"]]
    return project["state"] == "active" and org.records["customers"][project["customer"]]["state"] == "active"


def attached_to(row):
    return next((kind, row[kind]) for kind in ("project", "order", "task") if row.get(kind) is not None)


class Organisation:
    def __init__(self, row, size):
        self.id = row["id"]
        self.size = "largest" if size.endswith("-largest") else size
        self.zone = zone(row["zone"])
        self.today = REFERENCE.astimezone(self.zone).date()
        self.records = defaultdict(dict)
        self.role = defaultdict(list)
        self.tasks = defaultdict(list)
        self.assignees = {}
        self.visible = defaultdict(list)
        self.projects_visible = defaultdict(set)
        self.customers_visible = defaultdict(set)
        self.comments = defaultdict(list)
        self.notifications = defaultdict(list)
        self.committed = defaultdict(int)
        self.value = {}
        self.stock = defaultdict(list)
        self.intervals = defaultdict(list)

    def order_for(self, kind, identity):
        return identity if kind == "order" else self.records["tasks"][identity]["order"]

    def writable_parent(self, kind, identity):
        if kind == "project":
            return self.records["projects"][identity]["state"] == "active"
        order = self.records["work_orders"][self.order_for(kind, identity)]
        return active(self, order) and order["state"] not in ("closed", "cancelled")

    def index(self):
        r = self.records
        for member in r["memberships"].values():
            if member["state"] == "active":
                member["role"] = r["roles"][member["role"]]["name"]
                self.role[member["role"]].append(member)
        for task in r["tasks"].values():
            self.tasks[task["order"]].append(task)
            if task["state"] not in ("done", "cancelled") and task["start"]:
                self.intervals[task["assignee"]].append((
                    datetime.fromisoformat(task["start"]), datetime.fromisoformat(task["end"]),
                ))
        for order in r["work_orders"].values():
            identity = order["id"]
            project = r["projects"][order["project"]]
            tasks = self.tasks[identity]
            self.assignees[identity] = {task["assignee"] for task in tasks if task["assignee"]}
            for member in self.assignees[identity] | {order["owner"]}:
                self.visible[member].append(order)
                self.projects_visible[member].add(project["id"])
                self.customers_visible[member].add(project["customer"])
            value = sum(round_value(task["minutes"], task["rate"]) for task in tasks if task["state"] != "cancelled")
            self.value[identity] = value
            if order["approved"]:
                self.committed[project["id"]] += value
        for item in r["comments"].values():
            self.comments[attached_to(item)].append(item)
        for item in r["notifications"].values():
            self.notifications[item["recipient"]].append(item)
            if item["read"] is None:
                self.stock["unread_notification"].append(item)
        for item in r["attachments"].values():
            if self.writable_parent(*attached_to(item)):
                self.stock["deletable_attachment"].append(item)
        self.index_work_stock()

    def index_work_stock(self):
        for project in self.records["projects"].values():
            if project["state"] == "active":
                self.stock["active_project"].append(project)
        drafts = defaultdict(list)
        for order in self.records["work_orders"].values():
            if not active(self, order):
                continue
            key = order["id"]
            state = order["state"]
            tasks = self.tasks[key]
            if state in ("draft", "approved", "in_progress"):
                self.stock["editable_work_order"].append(order)
            if state == "draft":
                if max((task["position"] for task in tasks), default=0) < 1_000_000:
                    self.stock["draft_for_task_addition"].append(order)
                if 0 < self.value[key] <= self.headroom(order["project"]):
                    self.stock["approve_with_headroom"].append(order)
                    drafts[order["project"]].append(order)
            if state == "in_progress" and any(t["state"] == "done" for t in tasks) and all(
                t["state"] in ("done", "cancelled") for t in tasks
            ):
                self.stock["complete"].append(order)
            if state == "completed":
                self.stock["sign_off"].append(order)
                if any(t["state"] == "done" for t in tasks):
                    self.stock["refuse_sign_off"].append(order)
            for task in tasks:
                task_state = task["state"]
                if state in ("draft", "approved", "in_progress"):
                    if task_state == "to_do":
                        self.stock["edit_to_do"].append(task)
                    if task_state == "to_do" or (state != "draft" and task_state in ("in_progress", "blocked")):
                        self.stock["schedule"].append(task)
                        self.stock["reassign"].append(task)
                if state not in ("approved", "in_progress") or not task["assignee"]:
                    continue
                if task_state == "to_do":
                    self.stock["start"].append(task)
                if task_state == "in_progress":
                    self.stock["finish"].append(task)
                    self.stock["block"].append(task)
                if task_state == "blocked":
                    self.stock["unblock"].append(task)
        # Pair the smallest feasible draft with the largest remaining. Retain
        # at most one pair per project, so two pairs never compete for a budget.
        for project, orders in drafts.items():
            ordered = sorted(orders, key=lambda order: (self.value[order["id"]], order["id"]))
            if len(ordered) >= 2:
                left, right = ordered[-2:]
                if self.value[left["id"]] + self.value[right["id"]] > self.headroom(project):
                    self.stock["budget_exceeded"].append((left, right))
        self.stock["stale_version"] = self.stock["editable_work_order"]
        self.stock["schedule_overlap"] = self.stock["schedule"]

    def headroom(self, project):
        return self.records["projects"][project]["budget"] - self.committed[project]


class Catalog:
    def __init__(self, bundle, manifest=None):
        self.bundle = bundle
        self.manifest = manifest if manifest is not None else json.loads((bundle / "manifest.json").read_text())
        spec = SCALES.get(self.manifest["scale"])
        if spec is None:
            raise ValueError("install the dataset generator revision that defines this scale")
        self.orgs = {}
        self.by_size = defaultdict(list)
        for table, layout in LAYOUT.items():
            path = bundle / "tables" / f"{table}.copy"
            if digest_file(path) != self.manifest["tables"][table]["sha256"]:
                raise ValueError(f"{table}: COPY digest differs from the dataset manifest")
            observed = 0
            for row in rows(path, layout):
                observed += 1
                if table == "organisations":
                    size = spec.organisations[row["id"] - 1].name
                    org = Organisation(row, size)
                    self.orgs[org.id] = org
                    self.by_size[org.size].append(org)
                elif table != "activity_records":
                    self.orgs[row["organisation"]].records[table][row["id"]] = row
                else:
                    # Only unfiltered activity pages are planned. Do not retain
                    # the complete activity history in memory.
                    org = self.orgs[row["organisation"]]
                    if row["kind"] != "report":
                        org.records["activity_counts"][None] = org.records["activity_counts"].get(None, 0) + 1
            if observed != self.manifest["tables"][table]["count"]:
                raise ValueError(f"{table}: COPY row count differs from the dataset manifest")
        for org in self.orgs.values():
            org.index()
        self.objects = {item["key"]: item for item in self.manifest["objects"]}
