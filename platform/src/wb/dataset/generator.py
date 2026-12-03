from base64 import b64encode
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import timedelta
from itertools import count, islice, repeat
from os import process_cpu_count

import bcrypt

from wb.dataset.bundle import describe_inputs, write_bundle
from wb.dataset.history import CountRows, OrderPlan, Record, WorkHistory, activity
from wb.dataset.model import (
    ATTACHMENT_BANDS, DEFAULT_REVISION, HISTORY_START, LIFECYCLES, LOCAL, OVERDUE_STATES, PERMISSIONS,
    REFERENCE, REFERENCE_INSTANT, REVISIONS, ROLES, SCALES, SEED, SETTINGS, Ranked, Stream, email,
    history_dates, password, quotas, round_value,
    spread, task_counts, wire_time, zone,
)
from wb.dataset.objects import FORMATS

BCRYPT_ALPHABET = bytes.maketrans(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/",
    b"./ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789",
)
BUSINESSES = ("Civic Centre", "Oak Street Market", "Westside Library", "Riverfront School",
              "Foundry Business Park", "Harbour Clinic", "Birch Hotel", "North End Workshops")
PROJECTS = ("Routine maintenance", "Electrical safety", "Equipment replacement",
            "Winter service", "Workshop inspections", "Emergency lighting")


def hash_password(scale, org, identity):
    salt = Stream(scale, org, f"bcrypt/{identity}").digest()[:16]
    encoded = b64encode(salt).rstrip(b"=").translate(BCRYPT_ALPHABET)
    return bcrypt.hashpw(password(identity).encode("ascii"), b"$2b$12$" + encoded).decode("ascii")


def membership_groups(size):
    for role, total in zip(ROLES, size.memberships[:4], strict=True):
        yield role, "active", total
    for state, total in zip(("invited", "suspended"), size.memberships[4:], strict=True):
        yield "Technician", state, total


def shared_membership_key(size, organisation, role, index):
    if role == "Technician" and index == 1 and size == LOCAL:
        return ("locals", (organisation - 1) // 2)
    if index == 0 and ((organisation == 1 and role == "Technician")
                       or (size.name.endswith("-largest") and role == "Viewer")):
        return ("largest", 0)
    return None


def registering_organisations(scale):
    shared = set()
    for organisation, size in enumerate(scale.organisations, 1):
        for role, state, total in membership_groups(size):
            if state == "invited":
                continue
            for index in range(total):
                key = shared_membership_key(size, organisation, role, index) if state == "active" else None
                if key not in shared:
                    yield organisation
                    if key is not None:
                        shared.add(key)


@dataclass(frozen=True)
class Member:
    id: int
    user: int | None
    name: str | None
    role: str
    state: str

    def login(self):
        return {
            "membershipId": str(self.id), "userId": str(self.user), "role": self.role,
            "email": email(self.user), "password": password(self.user),
        }


class OrganisationHistory:
    def __init__(self, bundle, scale, size, identity, shared, attachments, password_hashes, revision):
        self.bundle = bundle
        self.scale = scale
        self.size = size
        self.id = identity
        self.start = HISTORY_START + timedelta(minutes=identity - 1)
        self.name = f"{size.name.replace('-', ' ').title()} Field Services {identity:04d}"
        self.currency, self.time_zone = SETTINGS[(identity - 1) % len(SETTINGS)]
        self.local_date = REFERENCE.astimezone(zone(self.time_zone)).date()
        self.shared = shared
        self.attachments = attachments
        self.password_hashes = password_hashes
        self.revision = revision
        self.roles = {role: [] for role in ROLES}
        self.members = {}
        self.customers = {}
        self.projects = {}
        self.targets = {}
        self.viewer_role_changes = []

    def stream(self, step):
        return Stream(self.scale, self.id, step)

    def log(self, instant, action, kind, record_id, before, after, *, actor=None):
        activity(self.bundle, self.id, actor or self.administrator, instant, action, kind,
                 record_id, before, after)

    def membership_reference(self, identity):
        return {"id": str(identity), "name": self.members[identity].name}

    def register_user(self, instant):
        identity = self.bundle.next_id("users")
        name = f"Field Services User {identity:08d}"
        self.bundle.row("users", identity, name, email(identity), next(self.password_hashes), instant, instant)
        return identity, name

    def add_membership(self, role, index, state, role_id):
        identity = self.bundle.next_id("memberships")
        founder = identity == self.administrator
        shared_key = shared_membership_key(self.size, self.id, role, index) if state == "active" else None
        reused = self.shared.get(shared_key)
        historical_role = self.technician_role if self.revision == 2 and role == "Viewer" else role_id
        created = self.start if founder else self.start + timedelta(milliseconds=3 * (identity - self.administrator))
        updated = created
        pending_email = f"invite{identity:08d}@seed.example.test"
        if founder or reused:
            user, name = reused or self.register_user(created)
            values = {"userId": str(user), "name": name, "email": email(user), "roleId": str(historical_role),
                      "state": "active"}
            self.log(created, "created", "membership", identity, None, values)
            version = 1
        else:
            address = f"u{self.bundle.next_id('users'):08d}@seed.example.test" if state != "invited" else pending_email
            values = {"userId": None, "name": None, "email": address, "roleId": str(historical_role),
                      "state": "invited"}
            self.log(created, "created", "membership", identity, None, values)
            user = name = None
            version = 1
            if state != "invited":
                updated += timedelta(milliseconds=1)
                user, name = self.register_user(updated)
                self.log(updated, "activated", "membership", identity,
                         {"userId": None, "name": None, "state": "invited"},
                         {"userId": str(user), "name": name, "state": "active"}, actor=identity)
                version += 1
            if state == "suspended":
                updated += timedelta(milliseconds=1)
                self.log(updated, "suspended", "membership", identity, {"state": "active"}, {"state": "suspended"})
                version += 1
        if shared_key is not None:
            self.shared[shared_key] = user, name
        if role_id != historical_role:
            updated = REFERENCE - timedelta(minutes=10)
            self.viewer_role_changes.append((identity, updated, historical_role, role_id))
            version += 1
        self.bundle.row("memberships", identity, self.id, user, pending_email if state == "invited" else None,
                        role_id, state, version, created, updated)
        self.members[identity] = Member(identity, user, name, role, state)
        if state == "active":
            self.roles[role].append(identity)

    def register(self):
        self.administrator = self.bundle.next_id("memberships")
        self.bundle.row(
            "organisations", self.id, self.name, self.currency, self.time_zone, 1, self.start, self.start,
        )
        self.log(self.start, "created", "organisation", self.id, None,
                 {"name": self.name, "currency": self.currency, "timeZone": self.time_zone})
        role_ids = {}
        for role, permissions in ROLES.items():
            identity = self.bundle.next_id("roles")
            role_ids[role] = identity
            self.bundle.row("roles", identity, self.id, role, role == "Administrator", True, 1, self.start, self.start)
            self.log(self.start, "created", "role", identity, None, {"name": role, "permissions": list(permissions)})
            for permission in permissions:
                self.bundle.row(
                    "role_permissions", self.bundle.next_id("role_permissions"), self.id, identity,
                    PERMISSIONS.index(permission) + 1, self.start, self.start,
                )
        self.technician_role = role_ids["Technician"]
        for role, state, total in membership_groups(self.size):
            for index in range(total):
                self.add_membership(role, index, state, role_ids[role])
        self.signers = self.roles["Administrator"] + self.roles["Manager"]

    def create_hierarchy(self):
        stream = self.stream("hierarchy")
        # The archived customers receive only their baseline project.
        customer_ranks = Ranked(range(self.bundle.next_id("customers"),
                                      self.bundle.next_id("customers") + self.size.customers), stream)
        archived = quotas(self.size.customers, (8, 92))[0]
        archived_customers = set(customer_ranks.items[-archived:]) if archived else set()
        active_ranks = Ranked((c for c in sorted(customer_ranks.items) if c not in archived_customers), stream)
        created = self.start + timedelta(seconds=10)
        for identity in sorted(customer_ranks.items):
            customer = Record(identity, created, {
                "name": f"{stream.choice(BUSINESSES)} {identity:06d}", "contactName": None,
                "email": f"site{identity:06d}@customers.example.test", "phone": None,
                "postalAddress": f"{1 + stream.below(499)} Workshop Road",
                "notes": None, "state": "active",
            })
            self.customers[identity] = customer
            self.log(created, "created", "customer", identity, None, customer.values)
        project_customers = sorted(self.customers) + [
            active_ranks.pick(stream) for _ in range(self.size.projects - self.size.customers)
        ]
        first_project = self.bundle.next_id("projects")
        archive_count = quotas(self.size.projects, (12, 88))[0]
        archive_projects = {
            identity for identity, customer in enumerate(project_customers, first_project)
            if customer in archived_customers
        }
        archive_candidates = [identity for identity in range(first_project, first_project + self.size.projects)
                              if identity not in archive_projects]
        stream.shuffle(archive_candidates)
        archive_projects.update(archive_candidates[:archive_count - len(archive_projects)])
        created += timedelta(seconds=1)
        for identity, customer in enumerate(project_customers, first_project):
            # Budget the whole possible approved stock for this project, with variation by site.
            budget = min(10**12, 500_000 * self.size.work_orders + 1000 * stream.below(1000))
            project = Record(identity, created, {
                "name": f"{stream.choice(PROJECTS)} {identity:06d}", "description": None,
                "customerId": str(customer), "budgetMinor": str(budget), "state": "active",
            })
            self.projects[identity] = project
        return archived_customers, archive_projects

    def plan_orders(self, archive_projects):
        count = self.size.work_orders
        stream = self.stream("order-lifecycles")
        states = spread(count, LIFECYCLES, tuple(LIFECYCLES.values()))
        stream.shuffle(states)
        first = self.bundle.next_id("work_orders")
        plans = [
            OrderPlan(first + index, index + 1, state, created)
            for index, (state, created) in enumerate(zip(states, history_dates(count), strict=True))
        ]
        by_state = {state: [] for state in LIFECYCLES}
        for plan in plans:
            by_state[plan.lifecycle].append(plan)
        task_counts(by_state, self.stream("task-counts"))

        layout = self.stream("project-work")
        closed = by_state["closed"].copy()
        layout.shuffle(closed)
        archived = sorted(archive_projects)
        for project_id, plan in zip(archived, closed, strict=False):
            plan.project = project_id
        active_projects = [identity for identity in self.projects if identity not in archive_projects]
        ranks = Ranked(active_projects, layout)
        remaining = [plan for plan in plans if not plan.project]
        layout.shuffle(remaining)
        for project, plan in zip(ranks.items, remaining, strict=False):
            plan.project = project
        for plan in remaining[len(ranks.items):]:
            plan.project = ranks.pick(layout)

        # Count task assignments separately from approval, cancellation and completion notifications.
        assignments = self.stream("assignments")
        assignable = plans.copy()
        assignments.shuffle(assignable)
        for plan in assignable:
            plan.assignments = min(3, plan.assignment_capacity)
        balance = 3 * count - sum(plan.assignments for plan in plans)
        for plan in assignable:
            extra = min(balance, plan.assignment_capacity - plan.assignments)
            plan.assignments += extra
            balance -= extra
        if balance:
            raise ValueError("assignment quota exceeds the legal task capacity")

        for plan in assignable[:quotas(count, (20, 80))[0]]:
            plan.comments += 1
        for plan, attachment in zip(assignable, self.attachments, strict=False):
            plan.attachment = attachment

        due_stream = self.stream("due-dates")
        due_orders = [plan for state in OVERDUE_STATES for plan in by_state[state]]
        signs = spread(len(due_orders), (-1, 0, 1), (20, 10, 70))
        due_stream.shuffle(signs)
        for plan, sign in zip(due_orders, signs, strict=True):
            plan.due = self.local_date + timedelta(days=sign * (1 + due_stream.below(90)))
        if self.revision == 2:
            self.compose_workload_stock(by_state)
        return plans

    def compose_workload_stock(self, by_state):
        progress = by_state["in_progress"].copy()
        self.stream("v2/in-progress-stock").shuffle(progress)
        for plan, stock in zip(progress, spread(len(progress), ("complete", "unblock", "finish"), (20, 20, 60)),
                               strict=True):
            plan.in_progress_stock = stock

        # Assignment notifications survive a role change. These memberships
        # take Technician assignments on closed work before becoming Viewers.
        closed = by_state["closed"].copy()
        stream = self.stream("v2/viewer-assignment-history")
        stream.shuffle(closed)
        viewers = self.roles["Viewer"]
        for index, plan in enumerate(closed[:quotas(len(closed), (15, 85))[0]]):
            plan.historical_assignee = viewers[index % len(viewers)]

    def set_conflict_budgets(self, plans):
        by_project = defaultdict(list)
        for plan in plans:
            by_project[plan.project].append(plan)
        draft_counts = {project: sum(plan.lifecycle == "draft" for plan in orders)
                        for project, orders in by_project.items()}
        candidates = [project for project, count in draft_counts.items() if count >= 2]
        self.stream("v2/budget-conflicts").shuffle(candidates)
        # Prefer projects with two drafts to leave the rest of the approval stock independent.
        candidates.sort(key=draft_counts.__getitem__)
        target = max(1, quotas(sum(draft_counts.values()), (5, 95))[0])
        selected = 0
        for project in candidates:
            committed = peak = 0
            drafts = []
            for plan in by_project[project]:
                if plan.lifecycle == "cancel_draft":
                    continue
                history = WorkHistory(self.scale, CountRows(), self, plan)
                history.run()
                estimates = [(round_value(task.values["estimatedMinutes"], int(task.values["hourlyRateMinor"])),
                              task.values["state"]) for task in history.tasks]
                total = sum(value for value, _ in estimates)
                if plan.lifecycle == "draft":
                    drafts.append(total)
                else:
                    # The full estimate is committed at approval. Later task
                    # cancellations reduce it before the next work order.
                    peak = max(peak, committed + total)
                    committed += sum(value for value, state in estimates if state != "cancelled")
            left, right = sorted(drafts)[-2:]
            budget = max(peak, committed + right)
            if budget < committed + left + right:
                self.projects[project].values["budgetMinor"] = str(budget)
                selected += 1
                if selected == target:
                    break
        if not selected:
            raise ValueError(f"organisation {self.id} has no legal budget-conflict project")

    def save_hierarchy(self, archived_customers, archived_projects):
        instant = REFERENCE - timedelta(minutes=5)
        for kind, records, archived in (
            ("project", self.projects, archived_projects), ("customer", self.customers, archived_customers),
        ):
            for record in records.values():
                values = record.values
                if record.id in archived:
                    changes = {"state": "archived"}
                    before = record.change(instant, changes)
                    self.log(instant, "archived", kind, record.id, before, changes)
                if kind == "project":
                    fields = (values["customerId"], values["name"], values["description"], values["budgetMinor"])
                else:
                    fields = tuple(values[key] for key in ("name", "contactName", "email", "phone", "postalAddress", "notes"))
                self.bundle.row(f"{kind}s", record.id, self.id, *fields, values["state"], record.version,
                                record.created, record.updated)
            instant += timedelta(milliseconds=1)

    def allot_edits(self, plans, baseline, archives):
        extras = 20 * self.size.work_orders - baseline - archives
        counter = CountRows()
        for plan in plans:
            WorkHistory(self.scale, counter, self, plan).run()
        extras -= counter.activity
        if extras < 0:
            raise ValueError("the required lifecycle history exceeds the activity record quota")
        for year, count in enumerate(quotas(extras, (20, 30, 50)), HISTORY_START.year):
            stream = self.stream(f"discretionary-edits/{year}")
            ranks = Ranked((plan for plan in plans if plan.created.year == year), stream)
            for _ in range(count):
                ranks.pick(stream).edits += 1

    def run(self):
        activity_start = self.bundle.counts["activity_records"]
        self.register()
        archived_customers, archived_projects = self.create_hierarchy()
        plans = self.plan_orders(archived_projects)
        # history_dates ends before the final archive commands.
        completion_count = sum(plan.lifecycle in ("completed", "closed") for plan in plans)
        notification_count = 4 * len(plans) + completion_count * (len(self.signers) - 1)
        self.read_through = self.bundle.counts["notifications"] + quotas(notification_count, (80, 20))[0]
        baseline = self.bundle.counts["activity_records"] - activity_start + len(self.projects)
        self.allot_edits(plans, baseline + len(self.viewer_role_changes),
                        len(archived_projects) + len(archived_customers))
        if self.revision == 2:
            self.set_conflict_budgets(plans)
        for project in self.projects.values():
            self.log(project.created, "created", "project", project.id, None, project.values)

        tech = self.roles["Technician"][0]
        probe = None
        for plan in plans:
            history = WorkHistory(self.scale, self.bundle, self, plan)
            history.run()
            if plan.lifecycle in OVERDUE_STATES:
                visible = any(task.values["assigneeId"] == str(tech) for task in history.tasks)
                self.targets.setdefault("visibleWorkOrderId" if visible else "hiddenWorkOrderId", str(plan.id))
                if visible and probe is None:
                    probe = history.detail()
        for identity, instant, prior, current in self.viewer_role_changes:
            self.log(instant, "updated", "membership", identity, {"roleId": str(prior)}, {"roleId": str(current)})
        self.save_hierarchy(archived_customers, archived_projects)
        self.bundle.row(
            "work_order_counters", self.bundle.next_id("work_order_counters"),
            self.id, len(plans), self.start, plans[-1].created,
        )
        logins = {role: self.members[members[0]].login() for role, members in self.roles.items()}
        return {
            "organisationId": str(self.id), "size": self.size.name, "timeZone": self.time_zone,
            "nextWorkOrderNumber": len(plans) + 1,
            "roleLogins": logins, "visibility": {"login": logins["Technician"], **self.targets},
        }, probe


def populate(bundle, scale, inputs, password_hashes, revision):
    for identity, permission in enumerate(PERMISSIONS, 1):
        instant = REFERENCE.replace(hour=0)
        bundle.row("permissions", identity, permission, instant, instant)

    attachment_count = sum(quotas(size.work_orders, (8, 92))[0] for size in scale.organisations)
    stream = Stream(scale.name, 0, "attachment-distribution")
    sizes = spread(attachment_count, ATTACHMENT_BANDS, (70, 24, 5, 1))
    parents = spread(attachment_count, ("project", "work_order", "task"), (15, 60, 25))
    formats = spread(attachment_count, FORMATS, (25, 25, 25, 25))
    for values in (sizes, parents, formats):
        stream.shuffle(values)
    attachments = ((parent, size, *kind) for parent, size, kind in zip(parents, sizes, formats, strict=True))

    organisations = []
    shared = {}
    cold_start = None
    for identity, size in enumerate(scale.organisations, 1):
        org = OrganisationHistory(bundle, scale.name, size, identity, shared,
                                  list(islice(attachments, quotas(size.work_orders, (8, 92))[0])),
                                  password_hashes, revision)
        metadata, probe = org.run()
        organisations.append(metadata)
        if cold_start is None:
            cold_start = {
                "login": metadata["roleLogins"]["Technician"], "organisationId": str(identity),
                "workOrderId": probe["id"], "method": "GET",
                "path": f"/organisations/{identity}/work-orders/{probe['id']}",
                "expectedStatus": 200, "expectedResponse": probe,
            }
    return {
        "scale": scale.name, "revision": revision, "seed": f"0x{SEED:016X}",
        "referenceInstant": REFERENCE_INSTANT,
        "historyStart": HISTORY_START.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "inputs": inputs, "organisations": organisations, "coldStartProbe": cold_start,
    }


def generate(root, output, scale="small", *, revision=DEFAULT_REVISION):
    if revision not in REVISIONS:
        raise ValueError("unsupported dataset revision")
    inputs = describe_inputs(root)
    allowed = set((root / "contract/time-zones.txt").read_text(encoding="ascii").splitlines())
    if invalid := {name for _, name in SETTINGS} - allowed:
        raise ValueError(f"organisation time zones outside the contract: {sorted(invalid)}")
    layout = SCALES[scale]

    def populate_with_hashes(bundle):
        # Submit cheap identity metadata up front so bcrypt can overlap the history replay.
        # map yields in user ID order regardless of which process finishes first.
        with ProcessPoolExecutor(max_workers=min(process_cpu_count() or 1, 24)) as workers:
            hashes = workers.map(hash_password, repeat(scale), registering_organisations(layout), count(1), chunksize=8)
            return populate(bundle, layout, inputs, hashes, revision)

    return write_bundle(output, populate_with_hashes)
