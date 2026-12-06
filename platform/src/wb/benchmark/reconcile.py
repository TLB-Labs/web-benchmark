"""Reconcile native observations against canonical PostgreSQL and object effects."""

from collections import Counter, defaultdict
from datetime import datetime
import json
import tempfile

from wb.benchmark.observations import Trace
from wb.benchmark.plan_io import open_plan, slots
from wb.runtime.services import digest_file

TABLES = {
    "work_order": ("work_orders", """
        'title', w.title, 'priority', w.priority, 'dueDate', w.due_date,
        'state', w.state, 'version', w.version, 'number', w.number
    """),
    "task": ("tasks", """
        'title', w.title, 'workOrderId', w.work_order_id::text, 'state', w.state,
        'version', w.version, 'actualMinutes', w.actual_minutes, 'lastReason', w.last_reason,
        'assignee', jsonb_build_object('id', w.assignee_membership_id::text),
        'scheduledStart', to_char(w.scheduled_start AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'),
        'scheduledEnd', to_char(w.scheduled_end AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
    """),
    "comment": ("comments", """
        'body', w.body, 'version', w.version,
        'parent', jsonb_build_object('type', CASE WHEN w.task_id IS NOT NULL THEN 'task' ELSE 'work_order' END,
                                    'id', coalesce(w.task_id, w.work_order_id)::text)
    """),
    "attachment": ("attachments", """
        'fileName', w.file_name, 'sizeBytes', w.size_bytes, 'objectKey', w.object_key,
        'parent', jsonb_build_object('type', CASE WHEN w.task_id IS NOT NULL THEN 'task'
                                                 WHEN w.work_order_id IS NOT NULL THEN 'work_order' ELSE 'project' END,
                                    'id', coalesce(w.task_id, w.work_order_id, w.project_id)::text)
    """),
    "notification": ("notifications", "'read', w.read_at IS NOT NULL"),
    "report": ("reports", """
        'key', w.idempotency_key, 'requesterId', w.requester_membership_id::text, 'projectId', w.project_id::text,
        'state', w.state, 'fromDate', w.from_date, 'toDate', w.to_date, 'finishedAt', w.finished_at,
        'objectKey', w.object_key
    """),
}
CREATE_KINDS = frozenset(("work_order", "task", "comment", "attachment", "report"))


def all_rows(plan_path, output, plan):
    for phase in plan["phases"]:
        trace = Trace(output, phase)
        for slot, observation in zip(slots(plan_path, phase, compressed=plan.get("compression") == "gzip"),
                                     trace, strict=True):
            if slot["ordinal"] != observation.ordinal:
                raise ValueError(f'{phase["id"]}: slot ordinals do not match')
            yield phase["id"], trace.anchor, slot, observation


def checked_id(identity):
    number = int(identity)
    if not 0 < number < 2**63 or str(number) != identity:
        raise ValueError("expected a positive canonical bigint ID")
    return number


def snapshot_sql(targets, manifest):
    yield "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SET LOCAL TIME ZONE 'UTC';"
    for kind, (table, fields) in TABLES.items():
        conditions = []
        if kind in CREATE_KINDS:
            conditions.append(f'w.id >= {int(manifest["tables"][table]["nextIdentity"])}')
        # Partition targets to keep the planner's IN expressions bounded.
        ids = sorted(checked_id(identity) for identity in targets[kind])
        for offset in range(0, len(ids), 10_000):
            conditions.append("w.id IN (" + ",".join(map(str, ids[offset:offset + 10_000])) + ")")
        if conditions:
            where = " OR ".join(conditions)
            yield f"""
                SELECT jsonb_build_object('kind', '{kind}', 'id', w.id::text,
                    'organisationId', w.organisation_id::text, {fields})
                FROM public.{table} w WHERE {where};
            """
    activity = int(manifest["tables"]["activity_records"]["nextIdentity"])
    notification = int(manifest["tables"]["notifications"]["nextIdentity"])
    yield f"""
        SELECT jsonb_build_object('kind', 'activity', 'organisationId', organisation_id::text,
            'actorId', actor_membership_id::text, 'action', action, 'recordKind', record_type,
            'recordId', record_id::text)
        FROM public.activity_records WHERE id >= {activity};
        SELECT jsonb_build_object('kind', 'event', 'organisationId', n.organisation_id::text,
            'recipientId', n.recipient_membership_id::text, 'actorId', n.actor_membership_id::text,
            'event', e.event, 'recordKind', e.record_type, 'recordId', e.record_id::text,
            'observedAt', n.created_at, 'commandId', n.command_id)
        FROM public.notifications n LEFT JOIN public.notification_events e
            ON (e.organisation_id, e.notification_id) = (n.organisation_id, n.id)
        WHERE n.id >= {notification};
        COMMIT;
    """


class Evidence:
    def __init__(self, rows, store=None):
        self.records = {}
        self.by_marker = defaultdict(list)
        self.activity = Counter()
        self.events = defaultdict(list)
        self.store = store
        self.keys = None
        for item in rows:
            kind, org = item["kind"], item["organisationId"]
            if kind == "activity":
                self.activity[org, item["actorId"], item["action"], item["recordKind"], item["recordId"]] += 1
            elif kind == "event":
                key = (org, item["actorId"], item["event"], item["recordKind"], item["recordId"], item["recipientId"])
                self.events[key].append(item)
            else:
                self.records[org, kind, item["id"]] = item
                for marker in ("title", "body", "fileName", "key"):
                    if item.get(marker):
                        self.by_marker[org, kind, marker, item[marker]].append(item)

    def find(self, org, effect):
        kind = effect["kind"]
        if identity := effect.get("id"):
            return self.records.get((org, kind, identity))
        (field, value), = effect["match"].items()
        rows = self.by_marker[org, kind, field, value]
        if len(rows) > 1:
            raise ValueError("duplicate committed records for a unique planned marker")
        return rows[0] if rows else None

    def object_present(self, key):
        if self.store is None:
            return None
        if self.keys is None:
            self.keys = set(self.store.list_keys())
        return key in self.keys


def snapshot(database, manifest, targets, store, *, spool=None):
    with tempfile.TemporaryFile(dir=spool) as script:
        for sql in snapshot_sql(targets, manifest):
            script.write(sql.encode())
        script.seek(0)
        with database.copy_session(stdin=script) as process:
            return Evidence((json.loads(line) for line in process.stdout), store)


def matches(observed, expected):
    if isinstance(expected, dict):
        return isinstance(observed, dict) and all(key in observed and matches(observed[key], value)
                                                  for key, value in expected.items())
    return observed == expected


def activity_key(slot, effect, identity):
    return (slot["organisationId"], slot["actor"]["membershipId"], effect["action"], effect["kind"], identity)


def outcome(slot, observation):
    if observation.correct and observation.status == slot["status"] and observation.problem == 0:
        return "accepted"
    if (observation.correct and observation.status == 409 and slot.get("conflict", {}).get("problem")
            == observation.problem):
        return "expected_rejection"
    return "incorrect"


class Reconciliation:
    def __init__(self, evidence, deletion_times=None, observe=None, *, deletion_present=None):
        self.evidence = evidence
        self.deletion_times = deletion_times
        self.deletion_present = deletion_present if deletion_present is not None else {}
        self.used_activity = Counter()
        self.used_events = Counter()
        self.pairs = defaultdict(list)
        self.counts = Counter()
        self.errors = Counter()
        self.error_examples = []
        self.job_latencies = defaultdict(list)
        self.observe = observe

    def emit(self, phase, slot, kind, **fields):
        if self.observe is not None:
            self.observe({"kind": kind, "phase": phase, "slot": slot["ordinal"], **fields})

    def issue(self, phase, slot, reason):
        self.errors[reason] += 1
        if len(self.error_examples) < 50:
            self.error_examples.append({"phase": phase, "slot": slot["ordinal"], "reason": reason})

    def inspect(self, phase, anchor, slot, observation):
        response = outcome(slot, observation)
        self.counts[response] += 1
        effect = slot.get("effect")
        if effect is None:
            if response == "incorrect":
                self.issue(phase, slot, "incorrect_response")
            return
        org = slot["organisationId"]
        actual = self.evidence.find(org, effect)
        identity = effect.get("id") or (actual["id"] if actual else None)
        if effect.get("delete"):
            committed = actual is None and self.evidence.activity[activity_key(slot, effect, identity)] > 0
        elif effect["kind"] == "report":
            # Submission commits independently of the report's terminal state.
            committed = actual is not None
        else:
            committed = matches(actual, effect["after"])
            if effect.get("action") and slot.get("guard") != "stale_version" and identity:
                committed |= self.evidence.activity[activity_key(slot, effect, identity)] > 0
        if response == "incorrect":
            self.issue(phase, slot, "incorrect_response")
        if (response == "accepted") != committed:
            self.issue(phase, slot, "response_commit_mismatch")
        self.emit(phase, slot, "committed-effect", effect=effect["kind"], response=response, committed=committed)
        if "conflict" in slot:
            pair = self.pairs[phase, slot["conflict"]["pair"]]
            pair.append((slot, response, committed))
            if (slot["guard"] != "stale_version" and not committed and response == "expected_rejection"
                    and (actual is None or actual.get("version") != slot["body"]["version"])):
                self.issue(phase, slot, "rejected_target_changed")
        if not committed:
            return
        self.counts["committed"] += 1
        if observation.id and str(observation.id) != identity:
            self.issue(phase, slot, "response_record_id_mismatch")
        if not effect.get("delete") and not matches(actual, effect["after"]):
            self.issue(phase, slot, "committed_state_mismatch")
        if effect.get("action"):
            self.used_activity[activity_key(slot, effect, identity)] += 1
        self.additional_effects(phase, slot, effect)
        self.jobs(phase, anchor, slot, observation, effect, actual, identity)

    def additional_effects(self, phase, slot, effect):
        org = slot["organisationId"]
        if effect.get("orderId"):
            order = self.evidence.records.get((org, "work_order", effect["orderId"]))
            if not order or order["version"] != effect["orderVersion"]:
                self.issue(phase, slot, "work_order_version_mismatch")
        for extra in effect.get("additional", ()):
            actual = self.evidence.find(org, extra)
            if not matches(actual, extra["after"]):
                self.issue(phase, slot, "cascaded_state_mismatch")
            self.used_activity[activity_key(slot, extra, extra["id"])] += 1

    def jobs(self, phase, anchor, slot, observation, effect, actual, identity):
        due = (anchor or 0) + observation.due
        if effect.get("delete"):
            present = self.evidence.object_present(effect["objectKey"])
            if present is not False:
                self.issue(phase, slot, "deletion_object_unverified")
            else:
                self.counts["deletedObjects"] += 1
            if self.deletion_times is not None:
                target = phase, slot["ordinal"]
                observed = self.deletion_times.get(target)
                last_present = self.deletion_present.get(target)
                if observed is not None:
                    self.job_latencies["fileDeletion"].append(observed - due)
                    self.emit(phase, slot, "job-observed", job="fileDeletion", latencyNS=observed - due)
                elif last_present is not None:
                    # Rank unfinished deletions after completed ones. There is
                    # no exact latency to publish for a still-present object.
                    self.job_latencies["fileDeletion"].append(float("inf"))
                    self.emit(phase, slot, "job-unfinished", job="fileDeletion", latencyLowerBoundNS=last_present - due)
                else:
                    self.issue(phase, slot, "deletion_latency_unobserved")
        if effect["kind"] in ("report", "attachment") and actual and not effect.get("delete"):
            key = actual.get("objectKey")
            if not key or self.evidence.object_present(key) is not True:
                self.issue(phase, slot, "committed_object_unverified")
        if effect["kind"] == "report" and actual.get("finishedAt"):
            self.latency(phase, slot, "report", actual["finishedAt"], due)
        commands = set()
        for job in effect.get("jobs", ()):
            actor = None if effect["kind"] == "report" else slot["actor"]["membershipId"]
            key = (slot["organisationId"], actor, job["event"], job["kind"] or effect["kind"],
                   job["id"] or identity, job["recipientId"])
            self.used_events[key] += 1
            events = self.evidence.events[key]
            if len(events) == 1:
                self.latency(phase, slot, "notification", events[0]["observedAt"], due)
                commands.add(events[0]["commandId"])
        if len(commands) > 1:
            self.issue(phase, slot, "command_fanout_split")

    def latency(self, phase, slot, kind, value, due):
        timestamp = datetime.fromisoformat(value)
        if due:
            elapsed = round(timestamp.timestamp() * 1_000_000_000) - due
            self.job_latencies[kind].append(elapsed)
            self.emit(phase, slot, "job-observed", job=kind, latencyNS=elapsed)

    def finish(self):
        from wb.benchmark.observations import percentile

        for (phase, _), pair in self.pairs.items():
            if sorted((state, committed) for _, state, committed in pair) != [
                ("accepted", True), ("expected_rejection", False),
            ]:
                self.issue(phase, pair[0][0], "conflict_pair_mismatch")
            else:
                self.counts["reconciledConflicts"] += 1
        event_counts = Counter({key: len(values) for key, values in self.evidence.events.items() if values})
        for name, expected, found in (
            ("activity", self.used_activity, self.evidence.activity),
            ("notification_event", self.used_events, event_counts),
        ):
            for discrepancy, diff in (("missing", expected - found), ("unexpected", found - expected)):
                if diff:
                    self.errors[f"{discrepancy}_{name}"] += sum(diff.values())
        latencies = {}
        for kind, values in self.job_latencies.items():
            p95 = percentile(values, 0.95)
            latencies[kind] = {"count": len(values), "p95NS": None if p95 == float("inf") else p95}
        return {"counts": self.counts, "errors": self.errors, "examples": self.error_examples,
                "jobLatencies": latencies, "reconciled": not self.errors}


def reconcile(plan_path, attempt_path, dataset_manifest, database, store=None, *, deletion_times=None,
              deletion_present=None, observe=None):
    plan = open_plan(plan_path)
    receipt = json.loads((attempt_path / "attempt.json").read_text())
    if receipt["planSha256"] != plan["sha256"]:
        raise ValueError("attempt belongs to a different plan")
    if plan["dataset"]["manifestSha256"] != digest_file(dataset_manifest):
        raise ValueError("reconciliation requires the plan's dataset manifest")
    targets = defaultdict(set)
    for _, _, slot, _ in all_rows(plan_path, attempt_path, plan):
        if effect := slot.get("effect"):
            for item in (effect, *effect.get("additional", ())):
                if item.get("id"):
                    targets[item["kind"]].add(item["id"])
            if effect.get("orderId"):
                targets["work_order"].add(effect["orderId"])
    evidence = snapshot(database, json.loads(dataset_manifest.read_text()), targets, store, spool=attempt_path)
    reconciler = Reconciliation(evidence, deletion_times, observe, deletion_present=deletion_present)
    for args in all_rows(plan_path, attempt_path, plan):
        reconciler.inspect(*args)
    return {"version": 1, "planSha256": plan["sha256"], "attemptId": receipt["attemptId"], **reconciler.finish()}
