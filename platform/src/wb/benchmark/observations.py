"""Read the native slot spool without inferring identity from completed iterations."""

from collections import Counter, defaultdict
from dataclasses import dataclass
import json
import math
import struct

from wb.benchmark.schedule import rate_tenths

HEADER = struct.Struct("<8s7q")
RECORD = struct.Struct("<5q3I2H3B1xHB1x")
NS = 1_000_000_000
WINDOW = 30 * NS


@dataclass(frozen=True, slots=True)
class Observation:
    ordinal: int
    due: int
    dispatch: int
    send: int
    receive: int
    complete: int
    id: int
    version: int
    sent: int
    received: int
    status: int
    error: int
    problem: int
    flags: int
    observed: int
    active_vus: int
    outcome: int

    @property
    def correct(self):
        return self.outcome == 3 and self.observed == 1 and self.flags == 1 and self.receive > 0


class Trace:
    def __init__(self, directory, phase, *, allow_partial=False):
        self.path = directory / f'{phase["id"]}.wbslots'
        self.count = phase["slots"]
        self.rate = rate_tenths(phase["rate"])
        self.unit_ns = 10 * NS
        self.anchor = None
        self.elapsed = None
        self.cpu = None
        self.max_in_flight = None
        self.available = self.count
        if not self.path.exists():
            return
        with self.path.open("rb") as stream:
            header = stream.read(HEADER.size)
        if len(header) != HEADER.size:
            raise ValueError(f"{self.path}: truncated observation header")
        magic, count, rate, unit, anchor, elapsed, cpu, in_flight = HEADER.unpack(header)
        size = self.path.stat().st_size
        expected = HEADER.size + RECORD.size * self.count
        if ((magic, count, rate, unit) != (b"WBSLOTS1", self.count, self.rate, self.unit_ns)
                or size > expected or (size != expected and not allow_partial)):
            raise ValueError(f"{self.path}: observation header does not match the plan")
        self.available = (size - HEADER.size) // RECORD.size
        self.anchor, self.elapsed, self.cpu, self.max_in_flight = anchor, elapsed, cpu, in_flight

    def __iter__(self):
        if self.anchor is None:
            for ordinal in range(self.count):
                yield self.decode(ordinal, (0,) * 15)
            return
        with self.path.open("rb") as stream:
            stream.seek(HEADER.size)
            ordinal = 0
            while ordinal < self.available and (data := stream.read(RECORD.size * min(8192, self.available - ordinal))):
                for item in RECORD.iter_unpack(data):
                    yield self.decode(ordinal, item)
                    ordinal += 1
            for ordinal in range(ordinal, self.count):
                yield self.decode(ordinal, (0,) * 15)

    def decode(self, ordinal, item):
        due = ordinal * self.unit_ns // self.rate
        if item[-1] > 3:
            raise ValueError(f"{self.path}: invalid outcome for slot {ordinal}")
        return Observation(ordinal, due, *item)


def percentile(values, share):
    if not values:
        return None
    values.sort()
    return values[math.ceil(len(values) * share) - 1]


def summarize(directory, phase):
    trace = Trace(directory, phase)
    dispatch, sends = defaultdict(list), defaultdict(list)
    counts = Counter()
    max_active = 0
    for row in trace:
        if row.outcome in (1, 2):
            counts["vuDrops" if row.outcome == 1 else "deadlineDrops"] += 1
            continue
        if row.outcome == 0:
            counts["unobserved"] += 1
            continue
        if row.observed and row.complete and row.send and row.receive:
            counts["completed"] += 1
        else:
            counts["interrupted"] += 1
        if row.correct:
            counts["correct"] += 1
        dispatch[row.due // WINDOW].append(row.dispatch - row.due)
        if row.send:
            sends[row.due // WINDOW].append(row.send - row.due)
        max_active = max(max_active, row.active_vus)
    resources_path = directory / f'{phase["id"]}.resources.json'
    resources = json.loads(resources_path.read_text()) if resources_path.is_file() else {}
    samples = resources.get("samples", [])
    return {
        "id": phase["id"], "scheduled": phase["slots"],
        "counts": {key: counts[key] for key in (
            "vuDrops", "deadlineDrops", "unobserved", "completed", "interrupted", "correct",
        )},
        "utcAnchorUnixNS": trace.anchor, "elapsedNS": trace.elapsed,
        "cpuCoresAverage": trace.cpu / trace.elapsed if trace.elapsed else None,
        "maxExecutingVUs": max_active, "maxInFlight": trace.max_in_flight,
        "dispatchP99NS": {key: percentile(values, 0.99) for key, values in dispatch.items()},
        "sendP99NS": {key: percentile(values, 0.99) for key, values in sends.items()},
        "cpuWindows": [
            {"fromNS": left["elapsedNS"], "toNS": right["elapsedNS"],
             "cores": (right["cpuNS"] - left["cpuNS"]) / (right["elapsedNS"] - left["elapsedNS"])}
            for left, right in zip(samples, samples[1:]) if right["elapsedNS"] > left["elapsedNS"]
        ],
        "cgroup": resources.get("cgroup", {}),
    }
