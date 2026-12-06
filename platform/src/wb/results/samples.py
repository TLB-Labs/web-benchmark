"""Bounded Zstandard Parquet shards and typed public sample projections."""

from collections import defaultdict
from dataclasses import asdict
from itertools import islice
import json
import re

import pyarrow as pa
import pyarrow.parquet as pq

from wb.benchmark.observations import Observation
from wb.benchmark.plan_io import encode
from wb.results import redact
from wb.results.format import MAX_ASSET_BYTES, VERSION, require

SHARD_ROWS = 250_000
TIMES = ("due", "dispatch", "send", "receive", "complete")
OBSERVATION_FIELDS = ("id", "version", "sent", "received", "status", "error", "problem", "flags", "observed", "active_vus", "outcome")
OUTCOMES = ("unobserved", "vu-drop", "deadline-drop", "dispatched")
I = pa.int64()
S = pa.string()
COLUMN_TYPES = {
    "slot-plans": [
        ("planSha256", S), ("phase", S), ("ordinal", I), ("operation", S), ("organisationId", I),
        ("targetId", I), ("organisationSize", S), ("membershipId", I), ("userId", I), ("role", S),
        ("guard", S), ("expectedStatus", I), ("conflictPair", I), ("conflictLeg", I), ("conflictProblem", I),
        ("inputs", S),
    ],
    "slot-outcomes": [
        ("attemptId", S), ("phase", S), ("ordinal", I), ("outcomeCode", S),
        *((f"{name}US", I) for name in TIMES),
        *((f"{name}NSRemainder", pa.uint16()) for name in TIMES),
        *((field, I) for field in OBSERVATION_FIELDS),
    ],
    "telemetry": [
        ("attemptId", S), ("ordinal", I), ("kind", S), ("utcUnixNS", I),
        ("offsetUS", I), ("offsetNSRemainder", pa.uint16()), ("values", S),
    ],
    "queue-events": [
        ("attemptId", S), ("ordinal", I), ("kind", S), ("phase", S), ("slot", I),
        ("utcUnixNS", I), ("values", S),
    ],
}
SCHEMAS = {table: pa.schema(columns, metadata={b"wb.table": table.encode(), b"wb.formatVersion": b"1"})
           for table, columns in COLUMN_TYPES.items()}


def plan_row(digest, phase, slot):
    row = redact.slotsafe(slot)
    row["inputs"] = encode(row["inputs"]).strip()
    return {"planSha256": digest, "phase": phase, **row}


def observation_row(identity, phase, row):
    values = asdict(row)
    result = {"attemptId": identity, "phase": phase, "outcomeCode": OUTCOMES[row.outcome]}
    for field in TIMES:
        value = values.pop(field)
        if value or field == "due":
            result[f"{field}US"], result[f"{field}NSRemainder"] = divmod(value, 1000)
    return result | values


def observation(row):
    for name in TIMES:
        micros, remainder = row[f"{name}US"], row[f"{name}NSRemainder"]
        require((micros is None and remainder is None and name != "due")
                or (micros is not None and remainder is not None and 0 <= remainder < 1000),
                "invalid slot offset")
    require(row["outcome"] in range(len(OUTCOMES)) and OUTCOMES[row["outcome"]] == row["outcomeCode"]
            and all(row[key] is not None and row[key] >= 0 for key in OBSERVATION_FIELDS), "invalid slot outcome")
    times = [(row[f"{key}US"] or 0) * 1000 + (row[f"{key}NSRemainder"] or 0) for key in TIMES]
    return Observation(row["ordinal"], *times, *(row[key] for key in OBSERVATION_FIELDS))


class Shards:
    def __init__(self, directory):
        self.directory = directory
        self.coverage = {}
        self.serial = defaultdict(int)

    def write(self, group, table, owner, phase, rows):
        stream = iter(rows)
        names = []
        while batch := list(islice(stream, SHARD_ROWS)):
            names.extend(self.batch(group, table, owner, phase, batch))
        return names

    def batch(self, group, table, owner, phase, batch):
        number = self.serial[group, table]
        name = f"{group}-{table}-{number:06d}.parquet"
        output = self.directory / name
        data = pa.Table.from_pylist(batch, schema=SCHEMAS[table])
        pq.write_table(data, output, compression="zstd", row_group_size=32_768,
                       write_page_checksum=True)
        if output.stat().st_size > MAX_ASSET_BYTES:
            output.unlink()
            require(len(batch) > 1, "one sample exceeds the shard limit")
            middle = len(batch) // 2
            return (self.batch(group, table, owner, phase, batch[:middle])
                    + self.batch(group, table, owner, phase, batch[middle:]))
        self.serial[group, table] += 1
        self.coverage[name] = {
            "executionGroup": group, "table": table, "owner": owner, "phase": phase,
            "rows": len(batch), "first": batch[0]["ordinal"], "last": batch[-1]["ordinal"],
        }
        return [name]


def read_rows(path, descriptor):
    coverage = descriptor["coverage"]
    schema = SCHEMAS[coverage["table"]]
    parquet = pq.ParquetFile(path, page_checksum_verification=True)
    meta = parquet.metadata
    require(parquet.schema_arrow.equals(schema, check_metadata=True) and meta.num_rows == coverage["rows"],
            "Parquet schema or sample count mismatch")
    require(all(meta.row_group(group).column(column).compression == "ZSTD"
                for group in range(meta.num_row_groups) for column in range(meta.num_columns)),
            "Parquet compression must be Zstandard")
    identity = "planSha256" if coverage["table"] == "slot-plans" else "attemptId"
    for batch in parquet.iter_batches(batch_size=8192):
        for row in batch.to_pylist():
            require(row[identity] == coverage["owner"] and
                    (coverage["phase"] is None or row["phase"] == coverage["phase"]), "sample key mismatch")
            yield row


CPU_FIELDS = ("usage_usec", "user_usec", "system_usec", "nr_periods", "nr_throttled", "throttled_usec",
              "nr_bursts", "burst_usec", "core_sched.force_idle_usec", "nice_usec")
MEMORY_FIELDS = (
    "anon", "file", "kernel", "kernel_stack", "pagetables", "sec_pagetables", "percpu", "sock", "vmalloc",
    "shmem", "zswap", "zswapped", "file_mapped", "file_dirty", "file_writeback", "swapcached", "anon_thp",
    "file_thp", "shmem_thp", "inactive_anon", "active_anon", "inactive_file", "active_file", "unevictable",
    "slab_reclaimable", "slab_unreclaimable", "slab", "workingset_refault_anon", "workingset_refault_file",
    "workingset_activate_anon", "workingset_activate_file", "workingset_restore_anon", "workingset_restore_file",
    "workingset_nodereclaim", "pgscan", "pgsteal", "pgscan_kswapd", "pgscan_direct", "pgscan_khugepaged",
    "pgsteal_kswapd", "pgsteal_direct", "pgsteal_khugepaged", "pgfault", "pgmajfault", "pgrefill",
    "pgactivate", "pgdeactivate", "pglazyfree", "pglazyfreed", "thp_fault_alloc", "thp_collapse_alloc",
    "numa_pages_migrated", "numa_pte_updates", "numa_hint_faults", "pgdemote_kswapd", "pgdemote_direct",
    "pgdemote_khugepaged", "pgdemote_proactive", "pgpromote_success", "zswpout", "zswpin", "zswpwb",
    "hugetlb", "pswpin", "pswpout", "pgscan_proactive", "pgsteal_proactive", "swpin_zero", "swpout_zero",
    "thp_swpout", "thp_swpout_fallback",
)
WAIT_TYPES = ("Activity", "BufferPin", "Client", "Extension", "IO", "IPC", "Lock", "LWLock", "Timeout",
              "InjectionPoint")
PG_DATABASE = ("numbackends", "xact_commit", "xact_rollback", "blks_read", "blks_hit", "tup_returned",
               "tup_fetched", "tup_inserted", "tup_updated", "tup_deleted", "conflicts", "temp_files",
               "temp_bytes", "deadlocks", "checksum_failures", "blk_read_time", "blk_write_time",
               "session_time", "active_time", "idle_in_transaction_time", "sessions", "sessions_abandoned",
               "sessions_fatal", "sessions_killed", "parallel_workers_to_launch", "parallel_workers_launched")
PG_WAL = ("wal_records", "wal_fpi", "wal_bytes", "wal_buffers_full")
PG_CHECKPOINTS = ("num_timed", "num_requested", "num_done", "restartpoints_timed", "restartpoints_req",
                  "restartpoints_done", "write_time", "sync_time", "buffers_written", "slru_written")
PG_IO = ("reads", "read_bytes", "read_time", "writes", "write_bytes", "write_time", "writebacks",
         "writeback_time", "extends", "extend_bytes", "extend_time", "hits", "evictions", "reuses",
         "fsyncs", "fsync_time")
REDIS_FIELDS = ("used_memory", "total_commands_processed", "total_error_replies", "rejected_connections",
                "aof_rewrites", "aof_rewrite_in_progress", "aof_delayed_fsync", "mainThreadTicks")
REDIS_COMMANDS = ("auth", "ping", "select", "client", "info", "get", "set", "del", "exists", "expire", "eval",
                  "evalsha", "script", "lpush", "rpush", "lpop", "rpop", "lrem", "llen", "blpop", "brpop",
                  "zadd", "zrange", "zrem", "zcard", "zcount", "zrangebyscore", "hget", "hset", "hgetall",
                  "multi", "exec", "publish", "sadd", "smembers", "srem", "incr", "mget", "scan")


IO_FIELDS = ("rbytes", "wbytes", "rios", "wios", "dbytes", "dios")


def disk_counters(rows):
    # /proc/diskstats places the device name after the major and minor
    # numbers. Publish only the benchmark drive's ordered numeric counters.
    if not isinstance(rows, list):
        return None
    output = []
    for row in rows:
        if not isinstance(row, str):
            continue
        match = re.fullmatch(r"[0-9]+ +[0-9]+ +(nvme[0-9]+n[0-9]+) +([0-9 ]+)", row.strip())
        if match:
            output.append([int(value) for value in match[2].split()])
    return output


def io_counters(rows):
    if not isinstance(rows, list):
        return None
    output = []
    for row in rows:
        if not isinstance(row, str):
            continue
        parts = row.split()
        if parts and re.fullmatch(r"[0-9]+:[0-9]+", parts[0]):
            output.append({key: int(value) for item in parts[1:] for key, _, value in [item.partition("=")]
                           if key in IO_FIELDS and value.isascii() and value.isdecimal()})
    return output


def cgroup_values(data, *, public=False):
    from wb.results.redact import INT, named, project

    pressure = lambda v: named(v, ("some", "full"), INT)
    io = (lambda rows: [named(row, IO_FIELDS, INT) for row in rows] if isinstance(rows, list) else None
          ) if public else io_counters
    disk = (lambda rows: rows if isinstance(rows, list) and all(
        isinstance(row, list) and all(type(value) is int for value in row) for row in rows
    ) else None) if public else disk_counters
    counters = lambda v: project(v, {
        "cpu": lambda n: named(n, CPU_FIELDS, INT), "memoryStat": lambda n: named(n, MEMORY_FIELDS, INT),
        "memoryEvents": lambda n: named(n, ("low", "high", "max", "oom", "oom_kill", "oom_group_kill"), INT),
        "ioPressureUS": pressure, "ioStat": io,
        **dict.fromkeys(("memoryPeakBytes", "memoryCurrentBytes", "swapBytes"), INT),
    })
    return project(data, {
        "groups": lambda v: named(v, redact.COMPONENTS, counters),
        "collectorCPUUS": INT, "generatorCPUUS": INT,
        "host": lambda v: project(v, {
            "busyTicks": lambda n: named(n, ("application", "support"), INT),
            "swapPages": INT, "thermalThrottle": INT, "cpuPressureUS": pressure,
            "ioPressureUS": pressure, "memoryPressureUS": pressure, "diskStats": disk,
            "frequenciesKHz": lambda n: redact.mapping(n, r"cpu[0-9]{1,3}", INT),
            "temperaturesMilliC": lambda n: redact.mapping(n, r"hwmon[0-9]{1,3}/temp[0-9]{1,3}_input", INT),
        }),
    })


def service_values(data):
    from wb.results.redact import INT, NUM, choose, named, project

    pg_io_labels = {
        "backend_type": choose("autovacuum launcher", "autovacuum worker", "background worker", "background writer",
                               "checkpointer", "client backend", "io worker", "standalone backend",
                               "startup", "walreceiver", "walsender", "walwriter"),
        "object": choose("relation", "temp relation", "wal"),
        "context": choose("normal", "vacuum", "bulkread", "bulkwrite", "init"),
    }
    return project(data, {
        "rustfs": lambda v: named(v, ("headNS", "status"), INT),
        "postgresql": lambda v: project(v, {
            "database": lambda n: named(n, PG_DATABASE, NUM), "wal": lambda n: named(n, PG_WAL, NUM),
            "checkpoints": lambda n: named(n, PG_CHECKPOINTS, NUM),
            "io": lambda n: [project(item, pg_io_labels | dict.fromkeys(PG_IO, NUM)) for item in n] if isinstance(n, list) else None,
            "waits": lambda n: named(n, WAIT_TYPES, INT), "connections": INT, "connectionRefusals": INT,
        }),
        "redis": lambda v: named(v, REDIS_FIELDS, INT) | named(
            v, (*(f"cmdstat_{name}" for name in REDIS_COMMANDS), "errorstat_OOM", "errorstat_ERR",
                "errorstat_WRONGTYPE", "errorstat_NOAUTH", "errorstat_BUSY"),
            lambda n: named(n, ("calls", "usec", "usec_per_call", "rejected_calls", "failed_calls", "count"), NUM),
        ),
    })


def queue_values(data):
    return redact.named(data, redact.QUEUE_KINDS, lambda v: redact.named(v, redact.QUEUE_FIELDS, redact.INT))


def telemetry_rows(attempt_id, streams):
    ordinal = 0
    for stream, transform in (("cgroups", cgroup_values), ("services", service_values)):
        first = None
        for row in streams(stream):
            mono = redact.INT(row.get("monotonicNS")) if stream == "cgroups" else None
            if first is None:
                first = mono
            offset, remainder = divmod(mono - first, 1000) if mono is not None else (None, None)
            yield {"attemptId": attempt_id, "ordinal": ordinal, "kind": stream, "utcUnixNS": row["unixNS"],
                   "offsetUS": offset, "offsetNSRemainder": remainder, "values": encode(transform(row)).strip()}
            ordinal += 1


def queue_rows(attempt_id, streams):
    ordinal = 0
    for stream in ("queue", "drain-queue"):
        for row in streams(stream):
            yield {"attemptId": attempt_id, "ordinal": ordinal, "kind": "depth", "utcUnixNS": row["unixNS"],
                   "values": encode(queue_values(row["kinds"])).strip()}
            ordinal += 1
    for row in streams("deletions"):
        for event in row["absent"]:
            yield {"attemptId": attempt_id, "ordinal": ordinal, "kind": "file-absent", "phase": event["phase"],
                   "slot": event["ordinal"], "utcUnixNS": event["observedUnixNS"],
                   "values": encode(redact.named(event, ("dueUnixNS",), redact.INT)).strip()}
            ordinal += 1
    for row in streams("effects"):
        values = redact.project(row, {
            "committed": redact.BOOL, "effect": redact.choose(*redact.EFFECT_KINDS),
            "response": redact.choose("accepted", "incorrect", "expected_rejection"),
            "job": redact.choose(*redact.QUEUE_KINDS), "latencyNS": redact.INT, "latencyLowerBoundNS": redact.INT,
        })
        yield {"attemptId": attempt_id, "ordinal": ordinal, "kind": row["kind"], "phase": row["phase"],
               "slot": row["slot"], "values": encode(values).strip()}
        ordinal += 1


def jsonl(path, *, partial=False):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if partial and not line.endswith("\n"):
                break
            yield json.loads(line)
