"""Capacity workload quotas and deterministic schedules."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from random import Random

from wb.dataset.model import quotas

MAX_RATE = 10_000
GROUP = 200
SIZES = ("local", "established", "largest")
MIXED = (("Technician", 55), ("Manager", 30), ("Viewer", 10), ("Administrator", 5))
TECHNICIAN_MANAGER = (("Technician", 75), ("Manager", 25))
MANAGER = (("Manager", 100),)


@dataclass(frozen=True)
class Operation:
    name: str
    method: str
    path: str
    count: int
    status: int = 200
    roles: tuple = MIXED
    guards: tuple = (("", 100),)


OPERATIONS = (
    Operation("listWorkOrders", "GET", "/work-orders", 44),
    Operation("getWorkOrder", "GET", "/work-orders/{id}", 26),
    Operation("listTasks", "GET", "/work-orders/{id}/tasks", 14, roles=TECHNICIAN_MANAGER),
    Operation("getTask", "GET", "/tasks/{id}", 10, roles=TECHNICIAN_MANAGER),
    Operation("getProject", "GET", "/projects/{id}", 10),
    Operation("listCustomers", "GET", "/customers", 8),
    Operation("listProjects", "GET", "/projects", 6),
    Operation("getDashboard", "GET", "/dashboard", 8),
    Operation("listComments", "GET", "/comments", 6, roles=TECHNICIAN_MANAGER),
    Operation("listNotifications", "GET", "/notifications", 6),
    Operation("downloadAttachment", "GET", "/attachments/{id}", 4),
    Operation("listActivityRecords", "GET", "/activity-log", 2, roles=(("Manager", 90), ("Administrator", 10))),
    Operation("createWorkOrder", "POST", "/work-orders", 6, 201, MANAGER, (("active_project", 100),)),
    Operation("createTask", "POST", "/work-orders/{id}/tasks", 4, 201, MANAGER, (("draft_for_task_addition", 100),)),
    Operation("updateWorkOrder", "PATCH", "/work-orders/{id}", 8, roles=MANAGER,
              guards=(("editable_work_order", 100),)),
    Operation("updateTask", "PATCH", "/tasks/{id}", 8, roles=MANAGER,
              guards=(("edit_to_do", 50), ("schedule", 30), ("reassign", 20))),
    Operation("transitionWorkOrder", "POST", "/work-orders/{id}/transitions", 4, roles=MANAGER,
              guards=(("approve_with_headroom", 40), ("complete", 30), ("sign_off", 25), ("refuse_sign_off", 5))),
    Operation("transitionTask", "POST", "/tasks/{id}/transitions", 8, roles=(("Technician", 90), ("Manager", 10)),
              guards=(("start", 40), ("finish", 40), ("block", 10), ("unblock", 10))),
    Operation("createComment", "POST", "/comments", 8, 201, TECHNICIAN_MANAGER),
    Operation("createAttachment", "POST", "/attachments", 6, 201, TECHNICIAN_MANAGER),
    Operation("deleteAttachment", "DELETE", "/attachments/{id}", 1, 204, MANAGER,
              (("deletable_attachment", 100),)),
    Operation("markNotificationRead", "PATCH", "/notifications/{id}", 1, 204, MIXED,
              (("unread_notification", 100),)),
    Operation("createReport", "POST", "/reports", 1, 202, (("Manager", 50), ("Viewer", 50)),
              (("project_30_days", 70), ("organisation_30_days", 25), ("organisation_90_days", 5))),
    Operation("createSession", "POST", "/session", 1, 200),
)
BY_NAME = {op.name: op for op in OPERATIONS}
CONFLICTS = (
    ("stale_version", "updateWorkOrder"),
    ("schedule_overlap", "updateTask"),
    ("budget_exceeded", "transitionWorkOrder"),
)


def rng(seed, *parts):
    label = "/".join(map(str, (seed, *parts))).encode("ascii")
    return Random(int.from_bytes(sha256(label).digest()[:16]))


def rate_tenths(value):
    try:
        rate = Decimal(value) * 10
        if not rate.is_finite() or rate != int(rate) or not 10 <= rate <= 10 * MAX_RATE:
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValueError("rate must be between 1 and 10000 on a 0.1/s grid") from None
    return int(rate)


@dataclass(frozen=True)
class Phase:
    name: str
    tenths: int
    seconds: int

    @property
    def count(self):
        return (self.tenths * self.seconds + 9) // 10

    def record(self):
        return {"id": self.name, "rate": str(Decimal(self.tenths) / 10), "seconds": self.seconds, "slots": self.count}


def warm_rate(rate):
    return min(rate, max(100, rate // 2))


def phases(rate, seconds=300, warm_seconds=60, overload=False, ceiling=None):
    if not 1 <= seconds <= 300 or not 0 <= warm_seconds <= 60:
        raise ValueError("hold duration must be 1–300 seconds and warm-up 0–60 seconds")
    if not overload:
        return ([Phase("warmup", warm_rate(rate), warm_seconds)] if warm_seconds else []) + [Phase("hold", rate, seconds)]
    base = max(10, rate * 7 // 10)
    spike = min(ceiling or 10 * MAX_RATE, rate * 125 // 100)
    return [
        Phase("warmup", warm_rate(base), 60), Phase("overload_base", base, 60),
        Phase("overload_spike", spike, 60), Phase("overload_recovery", base, 180),
    ]


@dataclass(frozen=True, slots=True)
class Arrival:
    ordinal: int
    operation: Operation
    size: str
    role: str
    guard: str
    pair: int | None = None
    leg: int = 0


def draw_bucket(rnd, options):
    value = rnd.randrange(100)
    for name, weight in options:
        value -= weight
        if value < 0:
            return name
    raise AssertionError("weights must sum to 100")


def schedule(seed, phase):
    """Balance all full groups. Draw separate seeded roles and sub-actions."""
    mix = rng(seed, phase.name, "mix")
    attributes = rng(seed, phase.name, "attributes")
    size_mix = tuple(zip(SIZES, (55, 30, 15), strict=True))
    for offset in range(0, phase.count, GROUP):
        count = min(GROUP, phase.count - offset)
        if count != GROUP:
            # Shares use half-percents. Apply largest remainder on the 200-slot denominator.
            counts = [count * op.count // GROUP for op in OPERATIONS]
            order = sorted(range(len(OPERATIONS)), key=lambda i: (-(count * OPERATIONS[i].count % GROUP), i))
            for index in order[:count - sum(counts)]:
                counts[index] += 1
        else:
            counts = [op.count for op in OPERATIONS]

        # Keep each pair adjacent and within one complete group. Defer the pair
        # until the last group of each complete 1,000-arrival interval.
        pair = None
        if count == GROUP and (offset + GROUP) % 1000 == 0:
            pair = (offset + GROUP) // 1000 - 1
            conflict, name = CONFLICTS[pair % len(CONFLICTS)]
            counts[OPERATIONS.index(BY_NAME[name])] -= 2
        ops = [op for op, quantity in zip(OPERATIONS, counts, strict=True) for _ in range(quantity)]
        sizes = [size for (size, _), quantity in zip(size_mix, quotas(count, (55, 30, 15)), strict=True)
                 for _ in range(quantity)]
        mix.shuffle(ops)
        mix.shuffle(sizes)
        if pair is not None:
            # Both legs must address a single organisation, so take two of an
            # already allocated size and put them back adjacent.
            at = mix.randrange(GROUP - 1)
            size = sizes.pop()
            sizes.remove(size)
            sizes[at:at] = [size, size]
            ops[at:at] = [BY_NAME[name], BY_NAME[name]]
        for index, (op, size) in enumerate(zip(ops, sizes, strict=True)):
            if pair is not None and index in (at, at + 1):
                yield Arrival(offset + index, op, size, "Manager", conflict, pair, index - at)
            else:
                yield Arrival(offset + index, op, size, draw_bucket(attributes, op.roles),
                              draw_bucket(attributes, op.guards))


def requirements(seed, attempt):
    """Count what has to be independently legal before any arrival is sent."""
    result = defaultdict(Counter)
    for phase in attempt:
        for slot in schedule(seed, phase):
            if slot.guard and slot.leg == 0:
                result[slot.size][(slot.operation.name, slot.guard, slot.role)] += 1
    return result
