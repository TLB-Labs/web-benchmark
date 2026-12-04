"""Bind arrivals to eligible actors, stable reads and independent writes."""

from bisect import bisect
from collections import Counter, defaultdict
from datetime import UTC, datetime, time, timedelta
from functools import lru_cache
from hashlib import sha256
from itertools import accumulate
from urllib.parse import urlencode
from uuid import UUID

from wb.benchmark.catalog import active, attached_to
from wb.benchmark.schedule import rng, schedule
from wb.dataset.model import ATTACHMENT_BANDS, OVERDUE_STATES, wire_time

ORDER_STATES = ("draft", "approved", "in_progress", "completed", "closed", "cancelled")
PRIORITIES = ("low", "normal", "high", "urgent")
KINDS = {"project": "project", "order": "work_order", "task": "task"}
TRANSITIONS = {
    "approve_with_headroom": ("approve", "approved"),
    "budget_exceeded": ("approve", "approved"),
    "complete": ("complete", "completed"),
    "sign_off": ("sign_off", "closed"),
    "refuse_sign_off": ("refuse_sign_off", "in_progress"),
    "start": ("start", "in_progress"),
    "finish": ("finish", "done"),
    "block": ("block", "blocked"),
    "unblock": ("unblock", "in_progress"),
}
PROBLEMS = {"stale_version": 1, "schedule_overlap": 2, "budget_exceeded": 3}


class StockError(ValueError):
    def __init__(self, phase, arrival):
        self.evidence = {
            "phase": phase, "slot": arrival.ordinal, "organisationSize": arrival.size,
            "role": arrival.role, "operation": arrival.operation.name, "guard": arrival.guard,
        }
        super().__init__("no independent eligible stock for " + str(self.evidence))


def wire_id(value):
    return str(value) if value is not None else None


def parent_fields(kind, identity):
    return {"type": KINDS[kind], "id": str(identity)}


def intervals(today, tz):
    day = today
    for _ in range(10):
        day += timedelta(days=1)
        while day.weekday() >= 5:
            day += timedelta(days=1)
        for tick in range(16):
            yield datetime.combine(day, time(9 + tick // 2, tick % 2 * 30), tz)


class AppointmentBook:
    def __init__(self):
        self.unavailable = {}

    def available(self, org, membership, rnd):
        key = org.id, membership
        timeline = self.unavailable.get(key)
        if timeline is None:
            starts = tuple(intervals(org.today, org.zone))
            busy = {
                start for start in starts
                if any(begin < start + timedelta(minutes=30) and start < end
                       for begin, end in org.intervals[membership])
            }
            timeline = self.unavailable[key] = (starts, busy)
        starts, busy = timeline
        length = rnd.randrange(1, 5)
        # The earliest fit produces adjacent appointments under load. Try
        # shorter lengths when a longer interval cannot fit.
        for width in range(length, 0, -1):
            for offset, start in enumerate(starts):
                if offset % 16 + width > 16:
                    continue
                cells = starts[offset:offset + width]
                if not any(cell in busy for cell in cells):
                    return cells
        return ()

    def occupy(self, org, membership, cells):
        self.unavailable[org.id, membership][1].update(cells)


class Pool:
    def __init__(self, rows):
        self.rows = rows
        self.zipf = tuple(accumulate((index + 1) ** -0.8 for index in range(len(rows))))

    def pick(self, rnd):
        if rnd.randrange(10) < 7:
            return self.rows[bisect(self.zipf, rnd.random() * self.zipf[-1])]
        return rnd.choice(self.rows)


class Planner:
    def __init__(self, catalog, seed):
        self.catalog = catalog
        self.seed = seed
        self.reserved = defaultdict(set)
        self.deleted = set()
        self.mutable_visibility = defaultdict(set)
        self.closing = defaultdict(set)
        self.added_tasks = defaultdict(set)
        self.read_notifications = set()
        self.spent = Counter()
        self.budget_conflict_projects = set()
        self.book = AppointmentBook()
        self.usage = Counter()
        self.writes = {}
        self.candidates = {}
        self.read_pools = lru_cache(maxsize=16_384)(self.read_pool)
        self.order_counts = lru_cache(maxsize=32_768)(self.order_count)

    def random(self, phase, slot):
        return rng(self.seed, phase, slot.ordinal, "target")

    def orgs(self, size, rnd):
        orgs = self.catalog.by_size[size]
        if not orgs:
            return
        start = rnd.randrange(len(orgs))
        for i in range(len(orgs)):
            yield orgs[(start + i) % len(orgs)]

    def plan(self, phases):
        # Reserve pairs first, then every write before selecting any read.
        # This keeps attachment reads stable and budget pairs exclusive.
        for pairs, guards in (
            (True, frozenset()),
            (False, frozenset(("complete", "refuse_sign_off", "sign_off", "unblock", "block", "finish",
                               "start", "approve_with_headroom", "draft_for_task_addition"))),
            (False, frozenset(("editable_work_order", "edit_to_do", "schedule", "reassign",
                               "deletable_attachment", "unread_notification"))),
        ):
            for phase in phases:
                for slot in schedule(self.seed, phase):
                    if pairs and slot.leg == 0 and slot.pair is not None:
                        first, second = self.reserve(phase.name, slot)
                        self.writes[phase.name, slot.ordinal] = first
                        self.writes[phase.name, slot.ordinal + 1] = second
                    elif not pairs and slot.pair is None and slot.guard in guards:
                        self.writes[phase.name, slot.ordinal] = self.reserve(phase.name, slot)[0]

    def reserve(self, phase, slot):
        rnd = self.random(phase, slot)
        for org in self.orgs(slot.size, rnd):
            result = self.reserve_in_org(org, phase, slot, rnd)
            if result:
                for spec in result:
                    self.usage[(org.size, org.id, spec["actor"]["membershipId"], slot.guard)] += 1
                return result
        raise StockError(phase, slot)

    def options(self, org, guard, rnd, *, role=""):
        key = org.id, guard, role
        if key not in self.candidates:
            candidates = org.stock[guard]
            if role == "Technician" and guard in ("start", "finish", "block", "unblock"):
                candidates = [item for item in candidates
                              if org.records["memberships"][item["assignee"]]["role"] == "Technician"]
            if guard == "unread_notification":
                candidates = [item for item in candidates
                              if org.records["memberships"][item["recipient"]]["role"] == role]
            self.candidates[key] = Pool(candidates)
        pool = self.candidates[key]
        if not pool.rows:
            return
        tried = set()
        for _ in range(min(32, len(pool.rows))):
            item = pool.pick(rnd)
            key = item[0]["id"] if isinstance(item, tuple) else item["id"]
            if key not in tried:
                tried.add(key)
                yield item
        start = rnd.randrange(len(pool.rows))
        for i in range(len(pool.rows)):
            item = pool.rows[(i + start) % len(pool.rows)]
            key = item[0]["id"] if isinstance(item, tuple) else item["id"]
            if key not in tried:
                yield item

    def reserve_in_org(self, org, phase, slot, rnd):
        guard = slot.guard
        members = org.role[slot.role]
        if not members:
            return None
        for item in self.options(org, guard, rnd, role=slot.role):
            member = rnd.choice(members)
            if guard == "unread_notification":
                if item["id"] not in self.read_notifications:
                    self.read_notifications.add(item["id"])
                    recipient = org.records["memberships"][item["recipient"]]
                    spec = self.request(org, recipient, slot, item["id"], {"read": True})
                    spec["effect"] = {"kind": "notification", "id": str(item["id"]), "after": {"read": True}}
                    return [spec]
                continue
            if guard == "deletable_attachment":
                kind, identity = attached_to(item)
                if item["id"] not in self.deleted and (
                    kind == "project" or org.order_for(kind, identity) not in self.closing[org.id]
                ):
                    self.deleted.add(item["id"])
                    spec = self.request(org, member, slot, item["id"])
                    spec["effect"] = {"kind": "attachment", "id": str(item["id"]), "delete": True,
                                      "objectKey": item["key"], "action": "deleted"}
                    return [spec]
                continue
            if guard == "budget_exceeded":
                if self.available_budget_pair(org, item):
                    self.budget_conflict_projects.add(item[0]["project"])
                    self.reserved[org.id].update(row["id"] for row in item)
                    return [self.edit(org, member, phase, slot, row, rnd, leg) for leg, row in enumerate(item)]
                continue
            is_task = slot.operation.name in ("updateTask", "transitionTask")
            order = org.records["work_orders"][item["order"]] if is_task else item
            if order["id"] in self.reserved[org.id]:
                continue
            if guard == "approve_with_headroom":
                project = order["project"]
                value = org.value[order["id"]]
                if project in self.budget_conflict_projects or self.spent[project] + value > org.headroom(project):
                    continue
                self.spent[project] += value
            if slot.role == "Technician":
                member = org.records["memberships"][item["assignee"]]
            if guard in ("schedule", "reassign", "schedule_overlap"):
                result = self.reserve_appointment(org, member, phase, slot, item, rnd)
                if result:
                    return result
                continue
            self.reserved[org.id].add(order["id"])
            if guard == "sign_off":
                self.closing[org.id].add(order["id"])
            if guard == "draft_for_task_addition":
                self.added_tasks[org.id].add(order["id"])
            if guard == "stale_version":
                return [self.edit(org, member, phase, slot, item, rnd, leg) for leg in range(2)]
            return [self.edit(org, member, phase, slot, item, rnd)]
        return None

    def available_budget_pair(self, org, pair):
        return pair[0]["project"] not in self.budget_conflict_projects and all(
            row["id"] not in self.reserved[org.id] for row in pair
        )

    def reserve_appointment(self, org, member, phase, slot, item, rnd):
        guard = slot.guard
        existing = item["assignee"]
        if guard == "schedule" and existing and item["start"] and rnd.randrange(5) == 0:
            # Keep the baseline interval reserved even when the edit clears it.
            schedule_fields = {"scheduledStart": None, "scheduledEnd": None}
            selected = [item]
        else:
            eligible = [m["id"] for role in ("Technician", "Manager", "Administrator") for m in org.role[role]]
            if guard == "reassign":
                eligible = [identity for identity in eligible if identity != existing]
            elif existing and guard == "schedule":
                eligible = [existing]
            rnd.shuffle(eligible)
            selected = [item]
            if guard == "schedule_overlap":
                other = next((t for t in self.options(org, guard, rnd, role=slot.role)
                              if t["order"] not in self.reserved[org.id] and t["order"] != item["order"]), None)
                if other is None:
                    return None
                selected.append(other)
            for identity in eligible:
                cells = self.book.available(org, identity, rnd)
                if cells:
                    self.book.occupy(org, identity, cells)
                    schedule_fields = {
                        "assigneeId": str(identity), "scheduledStart": wire_time(cells[0]),
                        "scheduledEnd": wire_time(cells[-1] + timedelta(minutes=30)),
                    }
                    break
            else:
                return None
        self.reserved[org.id].update(row["order"] for row in selected)
        if "assigneeId" in schedule_fields:
            for row in selected:
                if row["assignee"] and str(row["assignee"]) != schedule_fields["assigneeId"]:
                    self.mutable_visibility[org.id].add(row["order"])
        return [
            self.edit(org, member, phase, slot, row, rnd, leg, schedule_fields)
            for leg, row in enumerate(selected)
        ]

    def request(self, org, member, slot, identity=None, body=None, *, leg=0):
        op = slot.operation
        prefix = "" if op.name == "createSession" else f"/organisations/{org.id}"
        spec = {
            "ordinal": slot.ordinal + leg, "operation": op.name, "method": op.method,
            "path": prefix + op.path.format(id=identity), "status": op.status, "guard": slot.guard,
            "organisationSize": org.size, "organisationId": str(org.id),
            "actor": {"membershipId": str(member["id"]), "userId": str(member["user"]), "role": member["role"]},
        }
        if body is not None:
            spec["body"] = body
        if slot.pair is not None:
            spec["conflict"] = {"pair": slot.pair, "leg": leg, "problem": PROBLEMS[slot.guard]}
        return spec

    def edit(self, org, member, phase, slot, item, rnd, leg=0, schedule_fields=None):
        name, guard = slot.operation.name, slot.guard
        marker = f"{phase}-{slot.ordinal + leg}"
        identity = item["id"]
        task = name in ("updateTask", "transitionTask")
        kind = "task" if task or name == "createTask" else "work_order"
        order = org.records["work_orders"][item["order"]] if task else item
        if name == "createTask":
            body = {
                "title": f"Verify fittings {marker}", "estimatedMinutes": 35, "hourlyRateMinor": "9000",
                "position": 1 + max((t["position"] for t in org.tasks[identity]), default=0),
            }
            expect = {"workOrderId": str(identity), "title": body["title"], "state": "to_do", "version": 1}
        elif name == "updateWorkOrder":
            if guard == "stale_version":
                patch = {"title": f"Review access {marker}"}
            else:
                priority = rnd.choice([p for p in PRIORITIES if p != item["priority"]])
                patch = rnd.choice(({"title": f"Review access {marker}"}, {"priority": priority},
                                    {"dueDate": (org.today + timedelta(days=130 + rnd.randrange(30))).isoformat()}))
            body = {"version": item["version"], **patch}
            expect = {**patch, "version": item["version"] + 1}
        elif name == "updateTask":
            patch = schedule_fields or {"title": f"Review fixtures {marker}"}
            body = {"version": item["version"], **patch}
            expect = {key: value for key, value in patch.items() if key != "assigneeId"}
            for key in ("scheduledStart", "scheduledEnd"):
                if expect.get(key) is not None:
                    expect[key] = wire_time(datetime.fromisoformat(expect[key]).astimezone(UTC))
            if "assigneeId" in patch:
                expect["assignee"] = {"id": patch["assigneeId"]}
            expect["version"] = item["version"] + 1
        else:
            action, state = TRANSITIONS[guard]
            body = {"version": item["version"], "action": action}
            if action in ("block", "refuse_sign_off"):
                body["reason"] = f"Verify access before continuing {marker}."
            if action == "refuse_sign_off":
                done = next(task["id"] for task in org.tasks[identity] if task["state"] == "done")
                body["taskIds"] = [str(done)]
            if action == "finish":
                body["actualMinutes"] = 30 + rnd.randrange(91)
            expect = {"state": state, "version": item["version"] + 1}
        spec = self.request(org, member, slot, identity, body, leg=leg)
        spec["check"] = expect
        if name != "createTask":
            spec["check"]["id"] = str(identity)
        action_name = {"approve": "approved", "complete": "completed", "sign_off": "signed_off",
                       "refuse_sign_off": "refused_sign_off", "start": "started", "finish": "finished",
                       "block": "blocked", "unblock": "unblocked"}
        effect = {
            "kind": kind, "id": None if name == "createTask" else str(identity), "after": expect,
            "action": "created" if name == "createTask" else action_name.get(body.get("action"), "updated"),
            "orderId": str(order["id"]), "orderVersion": order["version"] + 1,
        }
        if name == "createTask":
            effect["match"] = {"title": body["title"]}
        if name == "updateTask" and "assigneeId" in body:
            effect["jobs"] = self.task_assignment_jobs(item, body["assigneeId"], member["id"])
        if name == "transitionTask" and body["action"] == "start" and order["state"] == "approved":
            effect["additional"] = [{"kind": "work_order", "id": str(order["id"]), "action": "started",
                                     "after": {"state": "in_progress"}}]
        if name == "transitionTask" and body["action"] == "finish":
            effect["after"]["actualMinutes"] = body["actualMinutes"]
        if name == "transitionTask" and body["action"] == "block":
            effect["jobs"] = self.jobs("task_blocked", [order["owner"]], member["id"])
        if name == "transitionWorkOrder":
            effect["jobs"] = self.order_transition_jobs(org, order, body, member["id"])
            if body["action"] == "refuse_sign_off":
                effect["additional"] = [
                    {"kind": "task", "id": task_id, "action": "reopened",
                     "after": {"state": "in_progress", "scheduledStart": None, "scheduledEnd": None,
                               "actualMinutes": None, "lastReason": body["reason"],
                               "version": org.records["tasks"][int(task_id)]["version"] + 1}}
                    for task_id in body["taskIds"]
                ]
        spec["effect"] = effect
        return spec

    @staticmethod
    def jobs(event, recipients, actor, *, kind=None, identity=None):
        return [dict(event=event, recipientId=str(recipient), kind=kind, id=identity)
                for recipient in sorted(set(recipients) - {None, actor})]

    def task_assignment_jobs(self, task, assignee, actor):
        old, new = task["assignee"], int(assignee)
        if old == new:
            return []
        return self.jobs("task_unassigned", [old], actor) + self.jobs("task_assigned", [new], actor)

    def order_transition_jobs(self, org, order, body, actor):
        action = body["action"]
        event = {"approve": "work_order_approved", "complete": "work_order_completed",
                 "sign_off": "work_order_signed_off", "refuse_sign_off": "work_order_sign_off_refused"}[action]
        recipients = [order["owner"]]
        if action == "complete":
            recipients = [m["id"] for role in ("Administrator", "Manager") for m in org.role[role]]
        result = self.jobs(event, recipients, actor)
        if action == "refuse_sign_off":
            for identity in body["taskIds"]:
                task = org.records["tasks"][int(identity)]
                result.extend(self.jobs("task_reopened", [task["assignee"]], actor, kind="task", identity=identity))
        return result

    def slots(self, phase):
        for slot in schedule(self.seed, phase):
            key = (phase.name, slot.ordinal)
            if key in self.writes:
                yield self.writes.pop(key)
            else:
                yield self.regular(phase.name, slot)

    def read_pool(self, organisation, member_id, kind, writable):
        org = self.catalog.orgs[organisation]
        member = org.records["memberships"].get(member_id)
        records = org.records
        stable_orders = [order for order in org.visible[member_id]
                         if order["id"] not in self.mutable_visibility[org.id]] if member else []
        stable_ids = {item["id"] for item in stable_orders}
        stable_projects = {item["project"] for item in stable_orders}
        if kind == "project" and member:
            ids = sorted(stable_projects)
        elif kind == "order" and member:
            ids = [item["id"] for item in stable_orders]
        elif kind == "task" and member:
            ids = [task["id"] for order in stable_orders for task in org.tasks[order["id"]]]
        elif kind == "attachment":
            ids = [item["id"] for item in records["attachments"].values()
                   if item["id"] not in self.deleted and (
                       not member or (
                           item["project"] in stable_projects if item["project"] else
                           org.order_for(*attached_to(item)) in stable_ids
                       )
                   )]
        elif kind == "active_project":
            ids = [item["id"] for item in org.stock["active_project"]]
        elif kind == "closed":
            ids = [item["id"] for item in records["work_orders"].values() if item["closed"]]
        else:
            ids = tuple(records[{"project": "projects", "order": "work_orders", "task": "tasks"}[kind]])
        if writable and kind in ("project", "order", "task"):
            ids = [identity for identity in ids if org.writable_parent(kind, identity) and (
                kind == "project" or org.order_for(kind, identity) not in (
                    self.reserved[org.id] if writable == "comment" else self.closing[org.id]
                )
            )]
        return Pool(ids)

    def visible_target(self, org, member, kind, rnd, *, writable=False):
        pool = self.read_pools(org.id, member["id"] if member["role"] == "Technician" else None, kind, writable)
        return pool.pick(rnd) if pool.rows else None

    def regular(self, phase, slot):
        rnd = self.random(phase, slot)
        name = slot.operation.name
        for org in self.orgs(slot.size, rnd):
            members = org.role[slot.role].copy()
            rnd.shuffle(members)
            for member in members:
                spec = self.request(org, member, slot)
                target = self.target(org, member, phase, slot, spec, rnd)
                if target is not False:
                    return spec
        raise StockError(phase, slot)

    def target(self, org, member, phase, slot, spec, rnd):
        name = slot.operation.name
        records = org.records
        marker = f"{phase}-{slot.ordinal}"
        if name == "createSession":
            spec["fixtureLoginUserId"] = str(member["user"])
        elif name == "createWorkOrder":
            projects = self.read_pools(org.id, None, "active_project", False)
            if not projects.rows:
                return False
            project = projects.pick(rnd)
            owner = rnd.choice(org.role["Manager"] + org.role["Administrator"])
            spec["body"] = {"projectId": str(project), "ownerId": str(owner["id"]), "title": f"Inspect installation {marker}"}
            spec["check"] = {"state": "draft", "version": 1, "title": spec["body"]["title"]}
            spec["effect"] = {"kind": "work_order", "id": None, "action": "created",
                              "match": {"title": spec["body"]["title"]}, "after": spec["check"]}
        elif name in ("getWorkOrder", "getProject", "getTask", "downloadAttachment", "listTasks"):
            kind = {"getWorkOrder": "order", "getProject": "project", "getTask": "task",
                    "downloadAttachment": "attachment", "listTasks": "order"}[name]
            identity = self.visible_target(org, member, kind, rnd)
            if identity is None:
                return False
            spec["path"] = f"/organisations/{org.id}" + slot.operation.path.format(id=identity)
            if kind == "attachment":
                item = records["attachments"][identity]
                spec["download"] = self.catalog.objects[item["key"]]
                spec["fileName"] = item["filename"]
            elif name == "listTasks":
                self.page(spec, {}, len(org.tasks[identity]), rnd)
                if identity not in self.added_tasks[org.id]:
                    spec["page"]["exactTotal"] = len(org.tasks[identity])
            else:
                spec["check"] = {"id": str(identity)}
        elif name in ("listComments", "createComment", "createAttachment"):
            kind = rnd.choices(("project", "order", "task"), (15, 60, 25))[0] if name == "createAttachment" else rnd.choice(("order", "task"))
            guard = "comment" if name == "createComment" else name == "createAttachment"
            identity = self.visible_target(org, member, kind, rnd, writable=guard)
            if identity is None:
                return False
            parent = parent_fields(kind, identity)
            if name == "listComments":
                self.page(spec, {"parentType": parent["type"], "parentId": parent["id"]},
                          len(org.comments[kind, identity]), rnd)
            elif name == "createComment":
                spec["body"] = {"parent": parent, "body": f"Checked site access and recorded readings {marker}."}
                spec["check"] = {"parent": parent, "version": 1}
                order = records["work_orders"][org.order_for(kind, identity)]
                assignees = [t["assignee"] for t in org.tasks[order["id"]] if t["state"] not in ("done", "cancelled")]
                if kind == "task":
                    assignees = [records["tasks"][identity]["assignee"]]
                spec["effect"] = {"kind": "comment", "id": None, "action": "created",
                                  "match": {"body": spec["body"]["body"]}, "after": spec["check"],
                                  "jobs": self.jobs("comment_added", [order["owner"], *assignees], member["id"])}
            else:
                band = rnd.choices(range(4), (70, 24, 5, 1))[0]
                fmt = rnd.randrange(4)
                spec["upload"] = {"parent": parent, "band": band, "variant": fmt, "marker": marker}
                spec["check"] = {"parent": parent, "sizeBytes": ATTACHMENT_BANDS[band]}
                filename = f"service-{marker}.{('txt', 'png', 'pdf', 'csv')[fmt]}"
                spec["check"]["fileName"] = filename
                spec["effect"] = {"kind": "attachment", "id": None, "action": "created",
                                  "match": {"fileName": filename}, "after": spec["check"]}
        elif name == "createReport":
            identity = self.visible_target(org, member, "closed", rnd)
            if identity is None:
                return False
            order = records["work_orders"][identity]
            last = datetime.fromisoformat(order["closed"]).astimezone(org.zone).date()
            days = 90 if slot.guard == "organisation_90_days" else 30
            start = last - timedelta(days=rnd.randrange(days))
            project = str(order["project"]) if slot.guard == "project_30_days" else None
            spec["body"] = {"projectId": project, "fromDate": start.isoformat(),
                            "toDate": (start + timedelta(days=days - 1)).isoformat()}
            key = str(UUID(bytes=sha256(f"{self.seed}/report/{marker}".encode()).digest()[:16], version=4))
            spec["headers"] = {"Idempotency-Key": key}
            spec["check"] = {**spec["body"], "requesterId": str(member["id"]), "state": "queued"}
            spec["effect"] = {"kind": "report", "id": None, "match": {"key": key}, "action": "requested",
                              "after": {**spec["body"], "requesterId": str(member["id"]), "state": "ready"},
                              "jobs": self.jobs("report_ready", [member["id"]], None)}
        elif name == "getDashboard":
            spec["checkFields"] = ["asOf", "activeCustomerCount", "activeProjectCount", "workOrderCountsByState",
                                   "taskCountsByState", "overdueWorkOrderCount"]
        elif name == "listWorkOrders":
            query = self.work_order_query(org, member, rnd)
            self.page(spec, query, self.order_counts(org.id, member["id"] if slot.role == "Technician" else None, tuple(query.items())), rnd)
        else:
            query, count = self.list_query(org, member, name, rnd)
            self.page(spec, query, count, rnd)
            if name in ("listCustomers", "listProjects") and member["role"] != "Technician":
                spec["page"]["exactTotal"] = count
        return True

    def work_order_query(self, org, member, rnd):
        mode = rnd.randrange(100)
        if mode >= 75:
            return {}
        orders = self.read_pools(org.id, member["id"] if member["role"] == "Technician" else None, "order", False)
        if not orders.rows:
            return {}
        order = org.records["work_orders"][orders.pick(rnd)]
        if mode < 30:
            if order["state"] in OVERDUE_STATES and rnd.randrange(2):
                return {"state": order["state"], "overdue": str(self.overdue(order, org)).lower()}
            return {"state": order["state"], "priority": order["priority"]}
        if mode < 55:
            query = str(order["number"]) if rnd.randrange(8) == 0 else " ".join(order["title"].split()[:2])
            return {"q": query, "priority": order["priority"]}
        assignees = sorted(org.assignees[order["id"]])
        assignee = rnd.choice(assignees) if assignees else member["id"]
        return {"state": order["state"], "assigneeId": str(assignee)}

    @staticmethod
    def overdue(order, org):
        return bool(order["due"] and order["state"] in OVERDUE_STATES and order["due"] < org.today.isoformat())

    def order_count(self, org_id, member_id, filters):
        org = self.catalog.orgs[org_id]
        pool = org.visible[member_id] if member_id else org.records["work_orders"].values()
        query = dict(filters)
        text = query.get("q", "").lower()
        return sum(
            active(org, order)
            and ("state" not in query or order["state"] == query["state"])
            and ("priority" not in query or order["priority"] == query["priority"])
            and ("overdue" not in query or str(self.overdue(order, org)).lower() == query["overdue"])
            and ("assigneeId" not in query or int(query["assigneeId"]) in org.assignees[order["id"]])
            and (not text or text in order["title"].lower() or text == str(order["number"]))
            for order in pool
        )

    def list_query(self, org, member, name, rnd):
        records = org.records
        member_id = member["id"]
        technician = member["role"] == "Technician"
        if name == "listActivityRecords":
            return {}, records["activity_counts"].get(None, 0)
        if name == "listNotifications":
            items = org.notifications[member_id]
            if rnd.randrange(2):
                return {"read": "false"}, sum(item["read"] is None for item in items)
            return {}, len(items)
        if name == "listCustomers":
            items = [item for item in records["customers"].values() if item["state"] == "active"
                     and (not technician or item["id"] in org.customers_visible[member_id])]
            if items and rnd.randrange(2):
                term = "no seeded site" if rnd.randrange(20) == 0 else rnd.choice(items)["name"].rsplit(" ", 1)[0]
                return {"q": term}, sum(term.lower() in item["name"].lower() for item in items)
            return {}, len(items)
        if name == "listProjects":
            items = [item for item in records["projects"].values() if item["state"] == "active"
                     and (not technician or item["id"] in org.projects_visible[member_id])]
            if items and rnd.randrange(2):
                customer = rnd.choice(items)["customer"]
                return {"customerId": str(customer)}, sum(item["customer"] == customer for item in items)
            return {}, len(items)
        raise AssertionError(f"unrecognised list operation {name}")

    @staticmethod
    def page(spec, query, matches, rnd):
        limit = rnd.choices((10, 25, 100), (15, 75, 10))[0]
        page = rnd.randrange(100)
        requested = 0 if page < 75 else limit * rnd.choice((1, 2)) if page < 95 else rnd.randrange(100, 501)
        deepest = max(0, (matches - 1) // limit * limit)
        offset = min(requested, deepest)
        spec["path"] += "?" + urlencode({**query, "limit": limit, "offset": offset})
        spec["page"] = {"offset": offset, "limit": limit, "seededTotal": matches}
