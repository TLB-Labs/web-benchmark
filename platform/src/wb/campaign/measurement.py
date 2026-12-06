"""Score slot and queue evidence and extract timed resource signals."""

from bisect import bisect_left
from collections import Counter, defaultdict
from math import ceil
from statistics import median

from wb.benchmark.observations import NS, Trace, percentile
from wb.benchmark.plan_io import slots
from wb.benchmark.runner import verify_caps

QUEUE_KINDS = {"notification": "notifications", "report": "reports", "fileDeletion": "file-deletions"}
JOB_LIMITS = {"notification": 10 * NS, "report": 60 * NS, "fileDeletion": 10 * NS}


class Foreground:
    def __init__(self):
        self.latencies = []
        self.correct = 0
        self.drops = 0
        self.contract_errors = 0
        self.unobserved = 0

    def add(self, row):
        self.correct += row.correct
        self.drops += row.outcome in (1, 2)
        self.unobserved += row.outcome == 0 or (row.outcome == 3 and not row.observed)
        self.contract_errors += bool(
            row.observed and not row.correct and 200 <= row.status < 500
        )
        self.latencies.append(row.receive - row.due if row.correct else float("inf"))

    def record(self):
        count = len(self.latencies)
        p95 = percentile(self.latencies, .95)
        p99 = percentile(self.latencies, .99)
        return {"scheduled": count, "correct": self.correct, "drops": self.drops,
                "unobserved": self.unobserved, "contractErrors": self.contract_errors,
                "p95NS": p95 if p95 != float("inf") else None,
                "p99NS": p99 if p99 != float("inf") else None,
                "p95Infinite": p95 == float("inf"), "p99Infinite": p99 == float("inf"),
                "passed": bool(count and p95 <= 250_000_000 and (count - self.correct) * 1000 <= count
                               and not self.contract_errors and not self.drops and not self.unobserved)}


def foreground_evidence(plan_directory, output, phase, *, compressed=False):
    trace = Trace(output, phase)
    pooled = Foreground()
    operation = defaultdict(Foreground)
    minutes = defaultdict(Foreground)
    expected_jobs = Counter()
    final = Foreground()
    duration = phase["seconds"]
    for slot, row in zip(slots(plan_directory, phase, compressed=compressed), trace, strict=True):
        pooled.add(row)
        if row.due >= max(0, duration - 60) * NS:
            final.add(row)
        operation[slot["operation"]].add(row)
        minutes[row.due // (60 * NS)].add(row)
        effect = slot.get("effect", {})
        if row.correct and not row.problem:
            expected_jobs["notification"] += bool(effect.get("jobs") and effect.get("kind") != "report")
            expected_jobs["report"] += effect.get("kind") == "report"
            expected_jobs["fileDeletion"] += bool(effect.get("delete"))
    pooled_evidence = pooled.record()
    return {"utcAnchorUnixNS": trace.anchor, "durationSeconds": duration, "pooled": pooled_evidence,
            "finalMinute": final.record(), "minutes": [data.record() for _, data in sorted(minutes.items())],
            "operations": {key: data.record() for key, data in operation.items()},
            "jobArrivals": dict(expected_jobs), "correctCompletionsPerSecond": pooled.correct / duration}


def validation_errors(receipt):
    invalid, generator = [], []
    if receipt["exitCode"]:
        invalid.append("generator_execution_incomplete")
    for phase in receipt["phases"]:
        counts = phase["counts"]
        accounted = sum(counts[key] for key in ("completed", "vuDrops", "deadlineDrops",
                                                 "unobserved", "interrupted"))
        if (not verify_caps(phase) or counts["unobserved"] or counts["interrupted"] or not phase["cpuWindows"]
                or accounted != phase["scheduled"]):
            invalid.append(f"{phase['id']}:missing_or_unreconciled_generator_evidence")
        if any(row["cores"] > 3.2 and row["toNS"] - row["fromNS"] >= 29_000_000_000
               for row in phase["cpuWindows"]):
            generator.append(f"{phase['id']}:generator_cpu")
        lateness = phase["dispatchP99NS"].values()
        if any(value > 5_000_000 for value in lateness) or counts["deadlineDrops"]:
            generator.append(f"{phase['id']}:dispatch_lateness")
    return invalid, generator


def queue_depth(samples, start, end):
    rows = [row["kinds"] for row in samples if start <= row["unixNS"] < end]
    if not rows:
        return None
    return {kind: median(sum(value for field, value in row[kind].items() if field != "terminal_failures")
                         for row in rows) for kind in rows[0]}


def queue_evidence(samples, phases, reconciliation, drained):
    depth_ok = True
    drift = {}
    coverage = True
    for name, phase in phases.items():
        if name == "warmup" or not phase["utcAnchorUnixNS"]:
            continue
        start = phase["utcAnchorUnixNS"]
        width = min(60, phase["durationSeconds"]) * NS
        end = start + phase["durationSeconds"] * NS
        first, last = queue_depth(samples, start, start + width), queue_depth(samples, end - width, end)
        if first is None or last is None:
            coverage = False
            continue
        allowable = {kind: max(1, ceil(phase["jobArrivals"].get(kind, 0) / phase["durationSeconds"]))
                     for kind in first}
        passed = all(last[kind] <= first[kind] + allowable[kind] for kind in first)
        if name in ("hold", "overload_base"):
            depth_ok &= passed
        drift[name] = {"first": first, "last": last, "allowance": allowable, "passed": passed}
    latencies = reconciliation["jobLatencies"]
    jobs_ok = all(item["p95NS"] is not None and 0 <= item["p95NS"] <= JOB_LIMITS[kind]
                  for kind, item in latencies.items())
    # Response/commit mismatches and unexpected effects remain distinct in the raw reconciliation.
    errors = {key: count for key, count in reconciliation["errors"].items() if key != "incorrect_response"}
    terminal = any(item["terminal_failures"] for row in samples for item in row["kinds"].values())
    return {"passed": bool(drained and depth_ok and jobs_ok and not errors and not terminal and coverage),
            "coverage": coverage, "drift": drift, "drained": drained, "terminalFailures": terminal,
            "effectErrors": errors, "latenciesPassed": jobs_ok}


def recovery_time(phases, queue_samples, queue):
    base = phases["overload_base"]
    recovery = phases["overload_recovery"]
    start = recovery["utcAnchorUnixNS"]
    baseline = queue["drift"].get("overload_base")
    if not (start and baseline and base["pooled"]["passed"]):
        return None
    for index, minute in enumerate(recovery["minutes"]):
        if not minute["passed"]:
            continue
        end = start + (index + 1) * 60 * NS
        depth = queue_depth(queue_samples, end - 60 * NS, end)
        if depth is not None and all(value <= baseline["first"][kind] + baseline["allowance"][kind]
                                     for kind, value in depth.items()):
            return (index + 1) * 60
    return None


def windows(samples, seconds=30):
    offsets = [row["monotonicNS"] for row in samples]
    for index, left in enumerate(samples):
        end = bisect_left(offsets, offsets[index] + seconds * NS, lo=index + 1)
        if end < len(samples):
            right = samples[end]
            yield left, right, (right["monotonicNS"] - left["monotonicNS"]) / NS


def busy_cores(left, right, interval, role):
    return (right["groups"][role]["cpu"]["usage_usec"] - left["groups"][role]["cpu"]["usage_usec"]) / (interval * 1e6)


def application_resources(samples):
    if not samples:
        return {}
    group_windows = list(windows(samples))
    components = {}
    for role in samples[0]["groups"]:
        components[role] = {
            "peakBytes": max(row["groups"][role]["memoryPeakBytes"] for row in samples),
            "peak30SecondBusyCPUs": max((busy_cores(left, right, seconds, role)
                                        for left, right, seconds in group_windows), default=None),
            "cpuMicroseconds": (samples[-1]["groups"][role]["cpu"]["usage_usec"]
                                - samples[0]["groups"][role]["cpu"]["usage_usec"]),
        }
    return {
        **components["application"], "components": components,
        "applicationAndServicesCPUMicroseconds": sum(item["cpuMicroseconds"] for item in components.values()),
        "generatorCPUMicroseconds": samples[-1]["generatorCPUUS"] - samples[0]["generatorCPUUS"],
    }
