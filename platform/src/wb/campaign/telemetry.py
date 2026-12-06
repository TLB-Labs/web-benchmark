"""Read-only observers for scored phases and drain."""

from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from heapq import heappop, heappush
import json
import os
from pathlib import Path
import re
from threading import Event, Thread
import time

from wb.benchmark.observations import NS, Trace
from wb.benchmark.plan_io import encode, slots
from wb.benchmark.schedule import rate_tenths
from wb.campaign.environment import CPU, GROUPS
from wb.campaign.measurement import QUEUE_KINDS, busy_cores, windows
from wb.runtime.cgroups import cpu_set, pid_cgroup
from wb.runtime.host import CGROUP, InvalidSetup, RuntimeFailure, docker, inspect, run
from wb.runtime.lifecycle import queue_counts
from wb.runtime.services import GIB, SERVICE_CAPS

COLLECTOR_CPUS = "11,23"
PG_COUNTERS = """
SELECT jsonb_build_object(
  'database', (SELECT to_jsonb(s) - ARRAY['datid','datname','stats_reset'] FROM pg_stat_database s
               WHERE datname = current_database()),
  'wal', (SELECT to_jsonb(s) - 'stats_reset' FROM pg_stat_wal s),
  'checkpoints', (SELECT to_jsonb(s) - 'stats_reset' FROM pg_stat_checkpointer s),
  'io', (SELECT jsonb_agg(to_jsonb(s) - 'stats_reset') FROM pg_stat_io s),
  'connections', (SELECT count(*) FROM pg_stat_activity WHERE usename = 'wb_entry'),
  'waits', (SELECT coalesce(jsonb_object_agg(wait_event_type, total), '{}'::jsonb)
             FROM (SELECT wait_event_type, count(*) AS total FROM pg_stat_activity
                   WHERE usename = 'wb_entry' AND state = 'active'
                     AND wait_event_type IS NOT NULL GROUP BY wait_event_type) AS waits)
);
"""
RIVER_DEPTH = """
SELECT jsonb_build_object('kind', j.kind,
  'queued', count(*) FILTER (WHERE j.state IN ('available','pending')),
  'scheduled_retries', count(*) FILTER (WHERE j.state IN ('retryable','scheduled')),
  'running', count(*) FILTER (WHERE j.state = 'running' OR r.id IS NOT NULL),
  'terminal_failures', count(*) FILTER (WHERE j.state IN ('cancelled','discarded')))
FROM wb_queue.river_job j
LEFT JOIN public.reports r ON j.kind = 'generate_report' AND j.state = 'discarded'
  AND r.organisation_id = (j.args->>'organisationId')::bigint AND r.id = (j.args->>'reportId')::bigint
  AND r.state IN ('queued','running')
WHERE j.queue = 'default' AND j.state != 'completed'
GROUP BY j.kind;
"""
LARAVEL_GO_DEPTH = """
WITH clock AS (SELECT now() AT TIME ZONE 'UTC' AS ts),
job_counts AS (
  SELECT payload::jsonb->>'job' AS kind,
    count(*) FILTER (WHERE reserved_at <= ts - interval '60 seconds'
      OR (reserved_at IS NULL AND available_at <= ts)) AS queued,
    count(*) FILTER (WHERE reserved_at > ts - interval '60 seconds') AS running,
    count(*) FILTER (WHERE reserved_at IS NULL AND available_at > ts) AS scheduled_retries
  FROM public.jobs CROSS JOIN clock WHERE queue = 'default' GROUP BY 1
), failures AS (
  SELECT payload::jsonb->>'job' AS kind, count(*) AS terminal_failures
  FROM public.failed_jobs WHERE queue = 'default' GROUP BY 1
)
SELECT jsonb_build_object('kind', kind, 'queued', coalesce(queued, 0), 'running', coalesce(running, 0),
  'scheduled_retries', coalesce(scheduled_retries, 0), 'terminal_failures', coalesce(terminal_failures, 0))
FROM job_counts FULL JOIN failures USING (kind);
"""


def inspect_queue(runtime, entry, build, services, *, timeout=5):
    queue = entry.data["queue"]
    counters = ("queued", "running", "scheduled_retries", "terminal_failures")
    result = {kind: dict.fromkeys(counters, 0) for kind in QUEUE_KINDS}
    if queue is None:
        return result
    if queue["names"] != ["default"]:
        output = runtime.entry_command(entry, build, services, "queueInspect", cpus=COLLECTOR_CPUS, timeout=timeout)
        counts = queue_counts(output, queue["names"])
        if set(counts) != set(QUEUE_KINDS.values()):
            raise InvalidSetup("queue inspection is missing a protocol job kind")
        return {kind: counts[name] for kind, name in QUEUE_KINDS.items()}
    # These backends use one physical queue. Read the same states as their
    # manifest inspector, grouped by job kind without returning job payloads.
    backend = queue["backend"]
    if backend == "River 0.51.2":
        sql = RIVER_DEPTH
        kinds = {"write_notifications": "notification", "generate_report": "report", "delete_file": "fileDeletion"}
    elif backend == "Laravel Go v0.1.1 PostgreSQL database queue":
        sql = LARAVEL_GO_DEPTH
        kinds = {"WriteNotifications": "notification", "Generate": "report", "DeleteFile": "fileDeletion",
                 "reports.generate": "report"}
    else:
        raise InvalidSetup("no per-kind observer for the declared default queue")
    for line in query(services, sql, timeout).splitlines():
        row = json.loads(line)
        raw = row.pop("kind") or ""
        kind = kinds.get(raw) or kinds.get(raw.rsplit(".", 1)[-1])
        if kind is None:
            # An unrecognised terminal failure still fails the drain gate.
            if row["terminal_failures"] and not any(row[key] for key in counters[:-1]):
                result["report"]["terminal_failures"] += row["terminal_failures"]
                continue
            raise InvalidSetup("queue observer found an unrecognised job kind")
        for key in counters:
            result[kind][key] += row[key]
    return result


def query(services, sql, timeout=5):
    database = services.database()
    return run("docker", *database.psql_arguments(), "--tuples-only", "--no-align", "--command",
               "SET default_transaction_read_only = on; " + sql, timeout=timeout).stdout.decode().removeprefix("SET\n")


def drain_queue(start, sample, periodic):
    """Look immediately after foreground settlement, then use the depth samples if busy."""
    settled = max(start, time.time_ns())
    deadline = start + 120 * NS

    def empty(row):
        return settled <= row["unixNS"] <= row["finishedUnixNS"] <= deadline and not any(
            value for counts in row["kinds"].values()
            for field, value in counts.items() if field != "terminal_failures"
        )

    remaining = (deadline - time.time_ns()) / NS
    if remaining <= 0 or periodic.failed:
        return None, None
    try:
        fresh = sample(timeout=min(5, remaining))
    except (OSError, ValueError, RuntimeFailure, KeyError):
        periodic.failed = True
        return None, None
    if empty(fresh):
        return fresh, fresh
    while not periodic.failed and time.time_ns() < deadline:
        if periodic.rows and (row := periodic.rows[-1])["unixNS"] >= fresh["finishedUnixNS"] and empty(row):
            return fresh, row
        time.sleep(min(.25, max(0, (deadline - time.time_ns()) / NS)))
    return fresh, None


def cgroup(name):
    state = inspect(name)
    if not state or not state["Running"]:
        raise InvalidSetup("a supporting container is unavailable before measurement")
    pid = state["Pid"]
    return CGROUP / pid_cgroup(pid), pid


def named_numbers(path):
    return {key: int(value) for key, value in (line.split() for line in path.read_text().splitlines())}


def pressure(path):
    return {line.split()[0]: int(line.rsplit("total=", 1)[1]) for line in path.read_text().splitlines()}


def resources(group):
    return {
        "cpu": named_numbers(group / "cpu.stat"), "memoryStat": named_numbers(group / "memory.stat"),
        "memoryEvents": named_numbers(group / "memory.events"),
        "memoryPeakBytes": int((group / "memory.peak").read_text()),
        "memoryCurrentBytes": int((group / "memory.current").read_text()),
        "swapBytes": int((group / "memory.swap.current").read_text()),
        "ioPressureUS": pressure(group / "io.pressure"), "ioStat": (group / "io.stat").read_text().splitlines(),
    }


def total_busy_by_group():
    ticks = {}
    for line in Path("/proc/stat").read_text().splitlines():
        name, *values = line.split()
        if re.fullmatch(r"cpu[0-9]+", name):
            ticks[int(name[3:])] = sum(int(values[index]) for index in (0, 1, 2, 5, 6, 7))
    return {group: sum(ticks[cpu] for cpu in cpu_set(mask)) for group, mask in GROUPS.items()}


def host_counters():
    vmstat = named_numbers(Path("/proc/vmstat"))
    return {"busyTicks": total_busy_by_group(),
            "swapPages": vmstat["pswpin"] + vmstat["pswpout"],
            "cpuPressureUS": pressure(Path("/proc/pressure/cpu")),
            "ioPressureUS": pressure(Path("/proc/pressure/io")),
            "memoryPressureUS": pressure(Path("/proc/pressure/memory")),
            "diskStats": [line.strip() for line in Path("/proc/diskstats").read_text().splitlines()
                          if line.split()[2].startswith("nvme")],
            "frequenciesKHz": {path.parent.parent.name: int(path.read_text())
                               for path in CPU.glob("cpu[0-9]*/cpufreq/scaling_cur_freq")},
            "thermalThrottle": sum(int(path.read_text()) for path in CPU.glob("cpu*/thermal_throttle/*throttle_count")),
            "temperaturesMilliC": {path.parent.name + "/" + path.name: int(path.read_text())
                                    for path in Path("/sys/class/hwmon").glob("hwmon*/temp*_input")}}


def redis_counters(services, pid):
    raw = docker("exec", "--env", "REDISCLI_AUTH", services.name("redis"), "redis-cli", "--raw",
                 "INFO", "stats", "memory", "persistence", "commandstats", "errorstats",
                 env={"REDISCLI_AUTH": services.keys["redis"]}, timeout=4).stdout.decode()
    fields = {"used_memory", "total_commands_processed", "total_error_replies", "rejected_connections",
              "aof_rewrites", "aof_rewrite_in_progress", "aof_delayed_fsync"}
    values = {}
    for line in raw.splitlines():
        key, _, value = line.partition(":")
        if key in fields and value.isdecimal():
            values[key] = int(value)
        elif key.startswith(("cmdstat_", "errorstat_")):
            values[key] = {field: float(number) for field, number in re.findall(r"([a-z_]+)=([0-9.]+)", value)}
    if not fields <= values.keys():
        raise InvalidSetup("Redis INFO is missing required counters")
    stat = Path(f"/proc/{pid}/task/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    values["mainThreadTicks"] = int(stat[11]) + int(stat[12])
    return values


@contextmanager
def collector_affinity():
    original = os.sched_getaffinity(0)
    os.sched_setaffinity(0, cpu_set(COLLECTOR_CPUS))
    try:
        yield
    finally:
        os.sched_setaffinity(0, original)


class Observer:
    def __init__(self, directory, take_sample, period):
        self.directory = directory
        self.take_sample = take_sample
        self.period = period
        self.rows = []
        self.failed = False
        self.sample_on_stop = False
        self.stop = Event()
        self.thread = Thread(target=self.record, daemon=True)

    def record(self):
        try:
            with collector_affinity(), self.directory.open("x", encoding="utf-8", buffering=1) as stream:
                tick = time.monotonic()
                while True:
                    stopping = self.stop.is_set()
                    if stopping and not self.sample_on_stop:
                        break
                    row = self.take_sample()
                    if row is not None:
                        stream.write(encode(row))
                        self.rows.append(row)
                    if stopping:
                        break
                    tick += self.period
                    self.stop.wait(max(0, tick - time.monotonic()))
                    tick = max(tick, time.monotonic() - self.period)
        except (OSError, ValueError, RuntimeFailure, KeyError):
            self.failed = True

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join()


class Observers:
    def __init__(self, runtime, entry, build, active, services, directory, container_name):
        self.groups = {"application": (CGROUP / runtime.slice(active).name, None)}
        self.services = services
        self.container_name = container_name
        self.generator_group = None
        self.generator_previous = 0
        for role in services.names:
            group, pid = cgroup(services.name(role))
            cpus, memory = SERVICE_CAPS[role]
            if ((group / "cpuset.cpus.effective").read_text().strip() != cpus
                    or (group / "memory.max").read_text().strip() != str(memory * GIB)
                    or (group / "memory.swap.max").read_text().strip() != "0"
                    or (group / "cpu.max").read_text().split()[0] != "max"):
                raise InvalidSetup(f"wrong live cgroup limits for {role}")
            self.groups[role] = group, pid
        if "redis" in self.groups:
            pids = (self.groups["redis"][0] / "cgroup.procs").read_text().split()
            self.redis_pid = next((int(pid) for pid in pids if
                                   Path(f"/proc/{pid}/comm").read_text().strip() == "redis-server"), None)
            if self.redis_pid is None:
                raise InvalidSetup("Redis main thread is not observable")
        self.inspect_queue = partial(inspect_queue, runtime, entry, build, services)
        self.resources = Observer(directory / "cgroups.jsonl", self.sample_resources, 1)
        self.counters = Observer(directory / "services.jsonl", self.sample_services, 5)
        self.queue = Observer(directory / "queue.jsonl", self.sample_queue, 5)

    def sample_queue(self, *, timeout=5):
        started = time.time_ns()
        kinds = self.inspect_queue(timeout=timeout)
        return {"unixNS": started, "kinds": kinds, "finishedUnixNS": time.time_ns()}

    def generator_cpu(self):
        # The runner has one container for all phases. Retain the last reading
        # once the container has exited, so drain deltas remain meaningful.
        if self.generator_group is None:
            state = inspect(self.container_name)
            if state and state["Running"]:
                try:
                    self.generator_group = CGROUP / pid_cgroup(state["Pid"])
                except FileNotFoundError:
                    pass
        if self.generator_group and (self.generator_group / "cpu.stat").is_file():
            try:
                self.generator_previous = named_numbers(self.generator_group / "cpu.stat")["usage_usec"]
            except FileNotFoundError:
                pass
        return self.generator_previous

    def sample_resources(self):
        return {"unixNS": time.time_ns(), "monotonicNS": time.monotonic_ns(),
                "collectorCPUUS": time.process_time_ns() // 1000, "generatorCPUUS": self.generator_cpu(),
                "groups": {role: resources(group) for role, (group, _) in self.groups.items()},
                "host": host_counters()}

    def sample_services(self):
        started = time.monotonic_ns()
        status = self.services.s3("HEAD", "/web-benchmark")
        evidence = {"unixNS": time.time_ns(), "rustfs": {"headNS": time.monotonic_ns() - started, "status": status},
                    "postgresql": json.loads(query(self.services, PG_COUNTERS))}
        logs = docker("logs", "--since", "5s", self.services.name("postgresql"), timeout=4).stderr
        evidence["postgresql"]["connectionRefusals"] = sum(
            line.count(message) for line in logs.splitlines() for message in (
                b"remaining connection slots are reserved", b"too many clients already",
            )
        )
        if "redis" in self.groups:
            evidence["redis"] = redis_counters(self.services, self.redis_pid)
        return evidence


class DeletionProbe:
    """Observe when sealed deletion targets first become absent, out of band."""

    WORKERS = 8

    def __init__(self, plan_directory, plan, output, store):
        self.output = output
        self.store = store
        self.pending = {}
        self.anchors = {}
        self.done = {}
        self.present = {}
        for phase in plan["phases"]:
            self.pending[phase["id"]] = (
                phase, [(slot["ordinal"], slot["effect"]["objectKey"]) for slot in
                        slots(plan_directory, phase, compressed=plan.get("compression") == "gzip")
                        if slot.get("effect", {}).get("delete")],
            )
        self.heap = []
        self.ready = deque()
        self.pool = ThreadPoolExecutor(max_workers=self.WORKERS)

    def poll(self, target):
        _, _, _, key = target
        status = self.store.status("HEAD", f"/{self.store.bucket}/{key}", timeout=.2)
        return status, time.time_ns()

    def sample(self):
        now = time.time_ns()
        for name, (phase, targets) in self.pending.items():
            if name not in self.anchors:
                try:
                    anchor = Trace(self.output, phase).anchor
                except ValueError:
                    # The native writer may still be opening and initialising its mmap.
                    continue
                if anchor:
                    self.anchors[name] = anchor
                    rate = rate_tenths(phase["rate"])
                    for ordinal, key in targets:
                        due = anchor + ordinal * 10 * NS // rate
                        heappush(self.heap, (due, name, ordinal, key))
        while self.heap and self.heap[0][0] <= now:
            self.ready.append(heappop(self.heap))

        rows = []
        remaining = len(self.ready)
        deadline = time.monotonic() + .75
        # Each target gets at most one poll per sample. Unfinished targets go
        # behind the remaining work, so a busy sample resumes where it left off.
        while remaining and time.monotonic() < deadline:
            batch = [self.ready.popleft() for _ in range(min(remaining, self.WORKERS))]
            remaining -= len(batch)
            for target, (status, observed) in zip(batch, self.pool.map(self.poll, batch)):
                due, name, ordinal, _ = target
                identity = name, ordinal
                if status == 404:
                    self.done[identity] = observed
                    self.present.pop(identity, None)
                    rows.append({"phase": name, "ordinal": ordinal, "observedUnixNS": observed, "dueUnixNS": due})
                else:
                    if status == 200:
                        self.present[identity] = observed
                    if observed - due < 130 * NS:
                        self.ready.append(target)
        return {"unixNS": now, "absent": rows}


def host_violations(samples):
    if not samples:
        return ["missing_host_samples"]
    reasons = set()
    first = samples[0]["host"]
    first_clock_offset = samples[0]["unixNS"] - samples[0]["monotonicNS"]
    for sample in samples:
        host = sample["host"]
        if abs(sample["unixNS"] - sample["monotonicNS"] - first_clock_offset) > 5_000_000:
            reasons.add("wall_clock_step")
        if host["swapPages"] != first["swapPages"] or any(group["swapBytes"] for group in sample["groups"].values()):
            reasons.add("swap_activity")
        if host["thermalThrottle"] > first["thermalThrottle"]:
            reasons.add("thermal_throttling")
    ticks = os.sysconf("SC_CLK_TCK")
    for left, right, seconds in windows(samples):
        for group in GROUPS:
            total = (right["host"]["busyTicks"][group] - left["host"]["busyTicks"][group]) / (ticks * seconds)
            if group == "application":
                measured = busy_cores(left, right, seconds, "application")
            else:
                measured = sum(busy_cores(left, right, seconds, role) for role in left["groups"]
                               if role != "application")
                measured += sum(right[key] - left[key] for key in ("generatorCPUUS", "collectorCPUUS")) / (1e6 * seconds)
            if total - measured > .05 * len(cpu_set(GROUPS[group])):
                reasons.add("unrelated_host_activity")
    return sorted(reasons)


def supporting_limits(samples, counters, app_cpus):
    """Require a saturation threshold plus rising waits or resource refusals."""
    if not counters:
        return ()
    limits = set()
    service_windows = list(windows([{**row, "monotonicNS": row["unixNS"]} for row in counters]))
    for left, right, seconds in windows(samples):
        aligned = next(((before, after, seconds) for before, after, seconds in service_windows
                        if abs(before["unixNS"] - left["unixNS"]) <= 6 * NS
                        and abs(after["unixNS"] - right["unixNS"]) <= 6 * NS), None)
        if not aligned:
            continue
        before, after, service_seconds = aligned
        for role, (mask, _) in SERVICE_CAPS.items():
            if role not in left["groups"]:
                continue
            old, new = before[role], after[role]
            cpu = busy_cores(left, right, seconds, role) >= .9 * len(cpu_set(mask))
            stall = (right["groups"][role]["ioPressureUS"]["full"] - left["groups"][role]["ioPressureUS"]["full"]
                     >= .10 * 1e6 * seconds)
            events = left["groups"][role]["memoryEvents"], right["groups"][role]["memoryEvents"]
            refused = events[1]["oom"] > events[0]["oom"]
            rising = False
            if role == "postgresql":
                rising = sum(new["waits"].values()) > sum(old["waits"].values())
                refused |= new["connections"] >= 90 and new["connectionRefusals"] > 0
            elif role == "redis":
                ticks = os.sysconf("SC_CLK_TCK")
                cpu |= new["mainThreadTicks"] - old["mainThreadTicks"] >= .9 * service_seconds * ticks
                refused |= new.get("errorstat_OOM", {}).get("count", 0) > old.get("errorstat_OOM", {}).get("count", 0)
                def mean_service_duration(stats):
                    calls = sum(value.get("calls", 0) for key, value in stats.items() if key.startswith("cmdstat_"))
                    elapsed = sum(value.get("usec", 0) for key, value in stats.items() if key.startswith("cmdstat_"))
                    return elapsed / calls if calls else 0
                rising = mean_service_duration(new) > mean_service_duration(old)
            else:
                rising = new["headNS"] > old["headNS"] and new["status"] == old["status"] == 200
            if refused or ((cpu or stall) and rising):
                limits.add({"postgresql": "database-limited", "redis": "redis-limited", "rustfs": "storage-limited"}[role])
                if busy_cores(left, right, seconds, "application") >= .9 * app_cpus:
                    limits.add("unresolved")
        if limits:
            # Credit the first demonstrated bottleneck. Simultaneous signals
            # are retained together and classified as unresolved.
            break
        if busy_cores(left, right, seconds, "application") >= .9 * app_cpus:
            break
    return tuple(sorted(limits))
