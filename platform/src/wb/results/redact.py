"""Project executor evidence to named public fields and typed values."""

import math
import re
from urllib.parse import parse_qsl, urlsplit

from wb.benchmark.schedule import BY_NAME, CONFLICTS
from wb.campaign.measurement import QUEUE_KINDS
from wb.campaign.protocol import LIMITS
from wb.results.format import COMMIT, PHASES, SHA, match

ROLES = ("Administrator", "Manager", "Technician", "Viewer")
SERVICES = ("postgresql", "redis", "rustfs")
COMPONENTS = ("application", *SERVICES)
STATES = ("active", "archived", "draft", "approved", "in_progress", "completed", "closed", "cancelled",
          "to_do", "blocked", "done", "queued", "ready", "failed")
PARENTS = ("work_order", "project", "task")
EVENTS = ("task_assigned", "task_unassigned", "task_blocked", "work_order_approved", "work_order_completed",
          "work_order_signed_off", "work_order_sign_off_refused", "comment_added", "report_ready")
GUARDS = {"", *(name for op in BY_NAME.values() for name, _ in op.guards), *(key for key, _ in CONFLICTS)}
REASONS = {
    "executor_interrupted", "foreground_objective", "queue_objective", "dropped_arrivals", "application_exit",
    "drops_without_independent_entry_failure", "search_budget", "search_budget_exhausted",
    "InvalidSetup", "RuntimeFailure", "ContainerExited", "OSError", "ValueError", "KeyError", "TimeoutError",
    "FileNotFoundError", "PermissionError", "CalledProcessError", "generator_execution_incomplete",
    "wall_clock_step", "swap_activity", "thermal_throttling", "unrelated_host_activity",
    "missing_host_samples", "missing_required_telemetry", "missing_deletion_telemetry", *LIMITS,
    "unrecognised_executor_reason",
    *(f"{phase}:{code}" for phase in PHASES for code in
      ("missing_or_unreconciled_generator_evidence", "generator_cpu", "dispatch_lateness")),
}
EFFECT_KINDS = ("work_order", "task", "attachment", "comment", "report", "notification")
EFFECT_ACTIONS = ("created", "updated", "deleted", "approved", "completed", "signed_off", "refused_sign_off",
                  "started", "finished", "blocked", "unblocked", "reopened", "requested")
EFFECT_ERRORS = (
    "incorrect_response", "response_commit_mismatch", "rejected_target_changed", "response_record_id_mismatch",
    "committed_state_mismatch", "work_order_version_mismatch", "cascaded_state_mismatch",
    "deletion_object_unverified", "deletion_latency_unobserved", "committed_object_unverified",
    "command_fanout_split", "conflict_pair_mismatch", "missing_activity", "unexpected_activity",
    "missing_notification_event", "unexpected_notification_event",
)
QUEUE_FIELDS = ("queued", "running", "scheduled_retries", "terminal_failures")
COUNTS = ("scheduled", "correct", "drops", "unobserved", "contractErrors")
NUM = lambda value: value if type(value) in (int, float) and math.isfinite(value) else None
INT = lambda value: value if type(value) is int else None
BOOL = lambda value: value if type(value) is bool else None
ID = lambda value: value if match(r"[1-9][0-9]{0,18}", value) else None
DIGEST = lambda value: value if match(SHA, value) else None
GIT = lambda value: value if match(COMMIT, value) else None
CPU_SET = lambda value: value if match(r"[0-9,-]{1,80}", value) else None
IMAGE = lambda value: value if match(r"(?:[a-z0-9./:_-]+@)?sha256:" + SHA, value) else None
SOURCE_PATH = r"(?:implementations|platform|compliance|schema|contract)/[a-zA-Z0-9_./-]+"
PIN_TEXT = lambda value: value if match(r"[A-Za-z0-9@+_. /:-]{1,100}", value) else None


def choose(*values):
    return lambda value: value if value in values else None


def project(data, fields):
    if not isinstance(data, dict):
        return {}
    return {key: safe for key, check in fields.items() if key in data and (safe := check(data[key])) is not None}


def named(data, keys, check):
    return project(data, dict.fromkeys(keys, check))


def mapping(data, key_pattern, check):
    if not isinstance(data, dict):
        return {}
    return project(data, {key: check for key in data if match(key_pattern, key)})


def reason_list(values):
    if not isinstance(values, (list, tuple)):
        return []
    return [code if isinstance(code, str) and code in REASONS else "unrecognised_executor_reason" for code in values]


def identity_list(values):
    if isinstance(values, list) and all(ID(value) is not None for value in values):
        return values
    return None


def body_inputs(data):
    date = lambda value: value if match(r"[0-9TZ:+.-]{10,32}", value) else None
    return project(data, {
        **dict.fromkeys(("projectId", "ownerId", "assigneeId", "customerId", "workOrderId", "requesterId"), ID),
        **dict.fromkeys(("version", "estimatedMinutes", "actualMinutes", "position", "sizeBytes"), INT),
        "hourlyRateMinor": ID, "taskIds": identity_list,
        "action": choose("approve", "complete", "sign_off", "refuse_sign_off", "start", "finish", "block", "unblock"),
        "priority": choose("low", "normal", "high", "urgent"), "state": choose(*STATES), "read": BOOL,
        **dict.fromkeys(("dueDate", "fromDate", "toDate", "scheduledStart", "scheduledEnd"), date),
        "parent": lambda value: project(value, {"id": ID, "type": choose(*PARENTS)}),
        "assignee": lambda value: project(value, {"id": ID}),
    })


def file_input(value):
    return project(value, {
        "sizeBytes": INT, "sha256": DIGEST, "band": choose(0, 1, 2, 3), "variant": choose(0, 1, 2, 3),
        "sample": choose(0, 1, 2, 3),
        "mediaType": choose("text/plain", "text/csv", "image/jpeg", "image/png", "application/pdf"),
    })


def effect_input(value):
    return project(value, {
        "kind": choose(*EFFECT_KINDS), "id": ID, "action": choose(*EFFECT_ACTIONS), "delete": BOOL,
        "orderId": ID, "orderVersion": INT, "after": body_inputs,
        "jobs": lambda rows: [
            project(row, {"event": choose(*EVENTS), "recipientId": ID, "kind": choose(*EFFECT_KINDS), "id": ID})
            for row in rows
        ] if isinstance(rows, list) else None,
        "additional": lambda rows: [
            project(row, {"kind": choose(*EFFECT_KINDS), "id": ID, "action": choose(*EFFECT_ACTIONS), "after": body_inputs})
            for row in rows
        ] if isinstance(rows, list) else None,
    })


def query_input(data):
    return project(data, {
        "state": choose(*STATES), "priority": choose("low", "normal", "high", "urgent"),
        "overdue": choose("true", "false"), "read": choose("true", "false"),
        "parentType": choose(*PARENTS), "parentId": ID, "assigneeId": ID, "customerId": ID,
        "searchBytes": INT,
    })


def plan_inputs(value):
    return project(value, {
        "request": body_inputs, "query": query_input, "expected": lambda v: body_inputs(v) | named(v, ("id",), ID),
        "page": lambda v: named(v, ("offset", "limit", "seededTotal", "exactTotal"), INT),
        "fixtureLoginUserId": ID, "file": file_input, "effect": effect_input,
    })


def slotsafe(slot):
    # Keep the canonical route's typed ID. Free-form query strings, raw request
    # bodies, headers and object keys are regenerated by the pinned planner.
    operation = slot["operation"]
    op = BY_NAME[operation]
    actor = slot["actor"]
    org = ID(slot["organisationId"])
    url = urlsplit(slot["path"])
    path = url.path
    prefix = "" if operation == "createSession" else f"/organisations/{org}"
    expected = prefix + op.path
    target = None
    if "{id}" in expected:
        route = re.escape(expected).replace(r"\{id\}", r"([1-9][0-9]{0,18})")
        matched = re.fullmatch(route, path)
        if matched:
            target = int(matched[1])
    elif path != expected:
        raise ValueError("slot route differs from the canonical operation")
    if (org is None or ID(actor["membershipId"]) is None or ID(actor["userId"]) is None
            or actor["role"] not in ROLES or slot["organisationSize"] not in ("local", "established", "largest")
            or slot["guard"] not in GUARDS or slot["status"] != op.status or slot["method"] != op.method
            or ("{id}" in expected and target is None)):
        raise ValueError("slot contains an invalid public fixture reference")
    query = dict(parse_qsl(url.query))
    if "q" in query:
        query["searchBytes"] = len(query["q"].encode())
    request = slot.get("body", {})
    file = slot.get("download", {})
    if upload := slot.get("upload"):
        request = {"parent": upload.get("parent")}
        file = upload | {"sample": slot["ordinal"] % 4, "sizeBytes": slot.get("check", {}).get("sizeBytes")}
    inputs = plan_inputs({
        "request": request, "query": query, "page": slot.get("page", {}), "expected": slot.get("check", {}),
        "fixtureLoginUserId": slot.get("fixtureLoginUserId"), "file": file, "effect": slot.get("effect", {}),
    })
    conflict = slot.get("conflict", {})
    return {
        "ordinal": slot["ordinal"], "operation": operation, "organisationId": int(org), "targetId": target,
        "organisationSize": slot["organisationSize"], "membershipId": int(actor["membershipId"]),
        "userId": int(actor["userId"]), "role": actor["role"], "guard": slot["guard"],
        "expectedStatus": op.status, "conflictPair": INT(conflict.get("pair")),
        "conflictLeg": choose(0, 1)(conflict.get("leg")), "conflictProblem": INT(conflict.get("problem")),
        "inputs": inputs,
    }


def https_source(value):
    if not isinstance(value, str) or len(value) > 400:
        return None
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    return value if (url.scheme == "https" and match(r"[a-zA-Z0-9.-]+", url.netloc) and not url.query
                     and match(r"/[a-zA-Z0-9_./@+%~:-]*", url.path)
                     and (not url.fragment or match(r"[a-zA-Z0-9_.-]+", url.fragment))) else None


def pin(value):
    return project(value, {"package": PIN_TEXT, "version": PIN_TEXT, "origin": https_source, "sha256": DIGEST,
                           "repository": https_source, "commit": GIT, "ref": PIN_TEXT})


def entry_pins(manifest):
    framework = manifest.get("framework", {})
    runtime = manifest.get("runtime", {})
    return {
        "framework": project(framework, {"name": PIN_TEXT, "channel": choose("stable", "beta", "dev"), "pin": pin,
                                         "channelEvidence": lambda v: project(v, {"url": https_source})}),
        "runtime": project(runtime, {"name": PIN_TEXT, "components": lambda v: mapping(v, r"[\w.-]{1,60}", pin)}),
        "contract": project(manifest.get("contract"), {"version": PIN_TEXT, "sha256": DIGEST}),
    }


def qualification(value):
    return project(value, {
        **dict.fromkeys(("configurationSha256", "reviewedInputSha256", "qualificationSha256",
                         "suiteSha256", "selectionSha256"), DIGEST),
        "attempt": lambda value: value if match(r"[0-9a-f]{24}", value) else None,
        "entryRevision": GIT,
    })


def frozen(value):
    return project(value, {
        **dict.fromkeys(("configurationSha256", "receiptSha256", "sweepSha256"), DIGEST),
        "source": choose("baseline"),
        "sweepId": lambda item: item if match(r"[0-9a-f]{24}", item) else None,
        "selected": lambda item: item if type(item) is int and 0 <= item < 12 else None,
        "bestPassingTuningRate": lambda item: item if type(item) is int and item >= 10 else None,
    })


def review_scope(value):
    return project(value, {
        "status": choose("passed", "pending", "failed"),
        "kind": choose("human", "independent-agent"),
        "scope": lambda scope: project(scope, {
            "profile": choose("idiomatic-production"), "entryRevision": GIT,
            "allocations": lambda v: named(v, ("baseline", "core-scaling", "memory-scaling"), DIGEST),
        }),
    })


def configuration(value, provenance):
    result = entry_pins(value.get("resolvedManifest", {}))
    for name in ("sources", "locks", "schema", "suite", "platformRules"):
        result[name] = mapping(value.get(name), SOURCE_PATH, DIGEST)
    result["images"] = mapping(value.get("images"), r"[a-z0-9_-]{1,50}", lambda v: project(v, {
        "image": IMAGE, "config": lambda v: v if match(r"(?:sha256:)?" + SHA, v) else None,
    }))
    process = lambda v: project(v, {
        "manifestDigest": lambda v: v if match(r"sha256:" + SHA, v) else None,
        "image": IMAGE, "cpuset": CPU_SET, "memoryBytes": INT, "swapBytes": INT, "shmBytes": INT,
    })
    result["processes"] = mapping(value.get("processes"), r"(?:web|nginx|worker/[a-z0-9_-]+/[0-9]+)", process)
    result["services"] = named(value.get("services"), SERVICES, process)
    topology = value.get("topology", {})
    result["topology"] = {
        "application": process(topology.get("application")),
        "smtSiblings": mapping(topology.get("smtSiblings"), r"[0-9]{1,3}",
                               lambda v: v if isinstance(v, list) and all(type(i) is int for i in v) else None),
    }
    result.update(project(provenance, {"entryManifestSha256": DIGEST, "commit": GIT, "buildKey": DIGEST}))
    result["ociArchiveSha256"] = mapping(provenance.get("ociArchiveSha256"), r"[a-z0-9_-]{1,50}", DIGEST)
    snapshot = provenance.get("snapshot", {})
    result["snapshot"] = project(snapshot, {
        "id": lambda v: v if match(r"[a-f0-9]{24}", v) else None,
        "receiptSha256": DIGEST, "archives": lambda v: named(v, SERVICES, DIGEST),
    })
    result["review"] = review_scope(provenance.get("review"))
    if "frozen" in value:
        result["frozen"] = frozen(value["frozen"])
    return result


def foreground(value):
    return project(value, {**dict.fromkeys(COUNTS, INT), **dict.fromkeys(("p95NS", "p99NS"), INT),
                           **dict.fromkeys(("p95Infinite", "p99Infinite", "passed"), BOOL)})


def resources(value):
    resource = lambda v: project(v, {
        "peakBytes": INT, "peak30SecondBusyCPUs": NUM, "cpuMicroseconds": INT,
    })
    return resource(value) | project(value, {
        "phasePeakEstablished": BOOL, "components": lambda v: named(v, COMPONENTS, resource),
        "applicationAndServicesCPUMicroseconds": INT, "generatorCPUMicroseconds": INT,
    })


def validity(value):
    return project(value, {
        **dict.fromkeys(("invalid", "generator", "supporting"), reason_list),
        **dict.fromkeys(("foreground", "queue", "drops", "independent_entry_failure", "overload",
                         "peak_established", "interrupted"), BOOL),
        "ceiling": choose(*LIMITS),
    }) if isinstance(value, dict) else None


def queue_summary(value):
    drift = lambda row: project(row, {
        **dict.fromkeys(("first", "last", "allowance"), lambda v: named(v, QUEUE_KINDS, NUM)), "passed": BOOL,
    })
    return project(value, {
        **dict.fromkeys(("passed", "coverage", "drained", "terminalFailures", "latenciesPassed"), BOOL),
        "drift": lambda v: named(v, PHASES, drift),
        "effectErrors": lambda v: named(v, EFFECT_ERRORS, INT),
    })


def reconciliation(value):
    return project(value, {
        "counts": lambda v: named(v, ("accepted", "expected_rejection", "incorrect", "committed",
                                      "deletedObjects", "reconciledConflicts"), INT),
        "errors": lambda v: named(v, EFFECT_ERRORS, INT),
        "jobLatencies": lambda v: named(v, QUEUE_KINDS, lambda row: named(row, ("count", "p95NS"), INT)),
        "reconciled": BOOL,
    })


def restore(value):
    return project(value, {
        **dict.fromkeys(("archiveVerificationSeconds", "metadataVerificationSeconds", "offlineRestoreSeconds",
                         "serviceStartupSeconds", "deltaApplySeconds",
                         "restoredDatasetChecksSeconds", "entryReadinessSeconds", "restoreToReadySeconds"), NUM),
        "archiveBytes": lambda v: named(v, SERVICES, INT),
        "copyAndSyncSeconds": lambda v: named(v, SERVICES, NUM),
        "receiptSha256": DIGEST,
    })


def runner(value):
    return project(value, {"k6Sha256": DIGEST, "k6Source": GIT, "replaySha256": DIGEST, "exitCode": INT})


def overload(value):
    return project(value, {"recoverySeconds": NUM, "spikeConfirmed": BOOL})


def teardown(value, *, public=False):
    out = named(value, ("invalid_setup",), BOOL)
    exits = value.get("exits", [])
    if not public:
        # Runtime container names contain private per-attempt identifiers.
        exits = list(exits.values()) if isinstance(exits, dict) else []
    if isinstance(exits, list) and exits:
        out["exits"] = [project(item, {"code": INT, "forced": BOOL, "oom_killed": BOOL}) for item in exits]
    return out


def phase_detail(value):
    return project(value, {
        "maxExecutingVUs": INT, "maxInFlight": INT, "cpuCoresAverage": NUM,
        "dispatchP99NS": lambda v: mapping(v, r"[0-9]+", INT),
        "sendP99NS": lambda v: mapping(v, r"[0-9]+", INT),
        "cpuWindows": lambda v: [project(row, {"fromNS": INT, "toNS": INT, "cores": NUM})
                                 for row in v] if isinstance(v, list) else None,
        "cgroup": cgroup_limits,
    })


def cgroup_limits(value):
    cap = lambda v: v if match(r"(?:max|[0-9]{1,20})", v) else None
    return project(value, {
        "cpuset.cpus.effective": CPU_SET, "memory.max": cap, "memory.swap.max": cap,
        "cpu.max": lambda v: v if match(r"(?:max|[0-9]{1,10}) [0-9]{1,10}", v) else None,
    })


def placement(value, attempt_id=None):
    if not isinstance(value, dict):
        return {}
    if attempt_id:
        prefix = f"wb-{attempt_id}-"
        roles = {}
        for name, record in value.items():
            if name.startswith(prefix) and isinstance(record, dict):
                roles[name.removeprefix(prefix)] = list(record.get("limits", {}).values())
    else:
        roles = value
    return mapping(roles, r"(?:nginx|web|worker-[a-z0-9_-]+-[0-9]+)",
                   lambda rows: [cgroup_limits(row) for row in rows] if isinstance(rows, list) else None)
