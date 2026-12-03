from bisect import bisect_right
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from importlib.resources import files
from itertools import accumulate
from zoneinfo import ZoneInfo

SEED = 0x57454242454E4348
DEFAULT_REVISION = 2
REVISIONS = (1, DEFAULT_REVISION)
REFERENCE = datetime(2026, 1, 1, 12, tzinfo=UTC)
REFERENCE_INSTANT = REFERENCE.isoformat(timespec="seconds").replace("+00:00", "Z")
HISTORY_START = REFERENCE.replace(year=REFERENCE.year - 3)

PERMISSIONS = (
    "update_organisation", "manage_memberships", "manage_roles", "manage_customers",
    "manage_projects", "see_all_work", "manage_work_orders", "approve_work_orders",
    "sign_off_work_orders", "own_work_orders", "be_assigned_tasks", "contribute",
    "see_activity_log", "see_reports",
)
ROLES = {
    "Administrator": PERMISSIONS,
    "Manager": PERMISSIONS[3:],
    "Technician": ("be_assigned_tasks", "contribute"),
    "Viewer": ("see_all_work", "see_reports"),
}
SETTINGS = (
    ("GBP", "Europe/London"), ("EUR", "Europe/Paris"), ("USD", "America/Los_Angeles"),
    ("JPY", "Asia/Tokyo"), ("KWD", "Asia/Kuwait"), ("USD", "Pacific/Honolulu"),
    ("EUR", "Europe/Helsinki"), ("USD", "Pacific/Guam"), ("GBP", "UTC"),
    ("USD", "Pacific/Kiritimati"),
)
LIFECYCLES = {
    "draft": 7, "approved": 8, "in_progress": 18, "completed": 7, "closed": 55,
    "cancel_draft": 1, "cancel_approved": 2, "cancel_in_progress": 2,
}
OVERDUE_STATES = ("draft", "approved", "in_progress")
ATTACHMENT_BANDS = (24 * 1024, 96 * 1024, 384 * 1024, 2 * 1024 * 1024)


@dataclass(frozen=True)
class OrganisationSize:
    name: str
    customers: int
    projects: int
    work_orders: int
    memberships: tuple[int, int, int, int, int, int]


LOCAL = OrganisationSize("local", 60, 100, 400, (1, 1, 7, 1, 1, 1))
ESTABLISHED = OrganisationSize("established", 250, 500, 1500, (2, 4, 43, 5, 3, 3))
SMALL_LARGEST = OrganisationSize("small-largest", 500, 1000, 3000, (2, 6, 88, 12, 6, 6))
GROWTH_LARGEST = OrganisationSize("growth-largest", 2000, 4000, 20_000, (4, 12, 464, 60, 30, 30))
ENTERPRISE_LARGEST = OrganisationSize("enterprise-largest", 10_000, 20_000, 100_000, (8, 24, 1888, 240, 120, 120))


@dataclass(frozen=True)
class Scale:
    name: str
    organisations: tuple[OrganisationSize, ...]


SCALES = {
    "small": Scale("small", (LOCAL,) * 8 + (ESTABLISHED, SMALL_LARGEST)),
    "growth": Scale("growth", (LOCAL,) * 80 + (ESTABLISHED,) * 19 + (GROWTH_LARGEST,)),
    "enterprise": Scale("enterprise", (LOCAL,) * 900 + (ESTABLISHED,) * 99 + (ENTERPRISE_LARGEST,)),
}


class Stream:
    """SHA-256 counter stream with unbiased integer sampling."""

    def __init__(self, scale, organisation, step):
        self.label = SEED.to_bytes(8, "big") + f"/{scale}/{organisation}/{step}/".encode("ascii")
        self.counter = 0

    def digest(self):
        block = sha256(self.label + self.counter.to_bytes(8, "big")).digest()
        self.counter += 1
        return block

    def below(self, upper):
        limit = (1 << 64) // upper * upper
        while True:
            value = int.from_bytes(self.digest()[:8], "big")
            if value < limit:
                return value % upper

    def shuffle(self, items):
        for index in range(len(items) - 1, 0, -1):
            target = self.below(index + 1)
            items[index], items[target] = items[target], items[index]

    def choice(self, items):
        return items[self.below(len(items))]


class Ranked:
    def __init__(self, items, stream):
        self.items = list(items)
        stream.shuffle(self.items)
        self.prefix = list(accumulate((1 << 40) // rank for rank in range(1, len(self.items) + 1)))

    def pick(self, stream):
        return self.items[bisect_right(self.prefix, stream.below(self.prefix[-1]))]


def quotas(total, percentages):
    counts, remainders = zip(*(divmod(total * share, 100) for share in percentages), strict=True)
    counts = list(counts)
    for index in sorted(range(len(counts)), key=lambda i: (-remainders[i], i))[:total - sum(counts)]:
        counts[index] += 1
    return counts


def spread(total, values, percentages):
    return [value for value, count in zip(values, quotas(total, percentages), strict=True) for _ in range(count)]


def zone(name):
    # Always use the locked wheel, independent of the benchmark machine's tzdata.
    with files("tzdata.zoneinfo").joinpath(*name.split("/")).open("rb") as source:
        return ZoneInfo.from_file(source, key=name)


def wire_time(value):
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def round_value(minutes, rate):
    return (minutes * rate + 30) // 60


def email(user_id):
    return f"u{user_id:08d}@seed.example.test"


def password(user_id):
    return f"WebBenchmark-fixture-v1-{user_id:08d}!"


def task_counts(groups, stream):
    sizes = tuple(range(2, 8))
    weights = (15, 25, 25, 20, 10, 5)
    by_state = {state: quotas(len(orders), weights) for state, orders in groups.items()}
    target = quotas(sum(map(len, groups.values())), weights)
    difference = [sum(group[i] for group in by_state.values()) - target[i] for i in range(len(sizes))]
    # Reconcile rounding across lifecycle groups while keeping each group's order count.
    for excess, extra in enumerate(difference):
        for _ in range(max(0, extra)):
            deficit = next(i for i, count in enumerate(difference) if count < 0)
            eligible = [state for state in groups if by_state[state][excess]]
            state = max(eligible, key=lambda s: (
                100 * (by_state[s][excess] - by_state[s][deficit])
                - len(groups[s]) * (weights[excess] - weights[deficit])
            ))
            by_state[state][excess] -= 1
            by_state[state][deficit] += 1
            difference[deficit] += 1
    for state, orders in groups.items():
        sizes_for_group = [size for size, count in zip(sizes, by_state[state], strict=True) for _ in range(count)]
        stream.shuffle(sizes_for_group)
        for order, count in zip(orders, sizes_for_group, strict=True):
            order.task_count = count


def history_dates(total):
    for year, count in enumerate(quotas(total, (20, 30, 50))):
        beginning = HISTORY_START.replace(year=HISTORY_START.year + year) + timedelta(days=2)
        end = beginning.replace(year=beginning.year + 1) - timedelta(days=4)
        for index in range(count):
            # Integer seconds leave room for successive millisecond commands within each order.
            yield beginning + timedelta(seconds=((end - beginning).days * 86400 * index) // count)
