"""Read the campaign ledger and export the allowlisted attempt evidence."""

from collections import defaultdict
from hashlib import sha256
import json
from subprocess import run

from ruamel.yaml import YAML

from wb.benchmark.observations import Trace
from wb.benchmark.plan_io import open_plan, slots
from wb.campaign.protocol import classify
from wb.campaign.state import open_state
from wb.compliance_inputs import committed_checkout, digest
from wb.dataset.revision import bound_manifest_sha256, published_manifest
from wb.results import redact
from wb.results.format import RECORDS, VERSION, check_file, index_unique, json_file, rate, require, safe_child, validate, write_json
from wb.results.samples import Shards, jsonl, observation_row, plan_row, queue_rows, telemetry_rows
from wb.tuning.freeze import receipt_format_valid, receipt_path, seal

DATASET_FIELDS = ("scale", "revision", "manifestSha256", "revisionRecordSha256")
COUNTS = ("scheduled", "unobserved", "vuDrops", "deadlineDrops", "completed", "interrupted", "correct")
SESSION = ("environmentSha256", "calibrationSha256", "plannedCalibrationSha256", "recheckSha256")
EMPTY_COUNTS = dict.fromkeys(COUNTS, 0)


def checkout_commit(root):
    return committed_checkout(root)


def git(root, *argv):
    result = run(("git", "-C", str(root), *argv), capture_output=True, check=False)
    require(result.returncode == 0, "cannot read pinned Git inputs")
    return result.stdout


def pick(record, fields):
    return {key: record[key] for key in fields if key in record}


def environment(data):
    # Host names, boot IDs, OS-release blobs, device names and command output
    # stay private. CPU topology uses logical indices and fixed field names.
    from wb.results.redact import BOOL, INT, NUM, CPU_SET, PIN_TEXT, choose, mapping, named, project

    return project(data, {
        "kernel": lambda v: v if redact.match(r"[0-9][0-9a-z.+-]{0,55}", v) else None,
        "processor": choose("AMD Ryzen 9 9900X 12-Core Processor"),
        "memoryKiB": INT, "smt": choose("0", "1"), "boost": choose("0", "1"), "uptimeSeconds": NUM,
        "microcode": lambda v: [i for i in v if redact.match(r"0x[0-9a-f]{1,16}", i)] if isinstance(v, list) else None,
        "bios": lambda v: project(v, {
            "bios_vendor": choose("American Megatrends International, LLC.", "American Megatrends Inc."),
            "bios_date": lambda v: v if redact.match(r"[0-9]{2}/[0-9]{2}/[0-9]{4}", v) else None,
            "bios_version": lambda v: v if redact.match(r"[0-9][A-Za-z0-9.]{0,15}", v) else None,
        }),
        "governors": lambda v: mapping(v, r"policy[0-9]{1,3}", choose("performance", "powersave", "schedutil",
                                                                       "ondemand", "conservative", "userspace")),
        "desktop": BOOL, "utcUnixNS": INT, "idleCheck": lambda v: project(v, {"idle": BOOL}),
        "disks": lambda v: named(v, ("evidence", "docker"), lambda d: project(d, {
            "filesystem": choose("ext4"), "freeBytes": INT, "model": choose("Samsung SSD 970 EVO Plus 1TB"),
        })),
        "topology": lambda v: mapping(v, r"[0-9]{1,3}", lambda row: project(row, {
            "topology/thread_siblings_list": CPU_SET, "cache/index3/shared_cpu_list": CPU_SET,
            "cache/index3/size": lambda v: v if redact.match(r"[0-9]+[KMG]", v) else None,
        })),
        "dockerPackages": lambda v: named(v, ("docker.io", "containerd", "runc", "docker-buildx", "docker-compose-v2"), PIN_TEXT),
    })


def calibration(data):
    return redact.project(data, {
        "version": redact.INT, "provisional": redact.BOOL, "k6Sha256": redact.DIGEST, "fixtureSha256": redact.DIGEST,
        "ceiling": lambda v: v if redact.match(r"[0-9]+(?:\.[0-9])?", v) else None,
        "cleanRates": lambda v: [i for i in v if redact.match(r"[0-9]+(?:\.[0-9])?", i)] if isinstance(v, list) else None,
        "holds": lambda v: [redact.project(item, {
            "rate": lambda r: r if redact.match(r"[0-9]+(?:\.[0-9])?", r) else None,
            "deliveryClean": redact.BOOL, "scheduled": redact.INT,
        }) for item in v] if isinstance(v, list) else None,
    })


def dataset_provenance(root, commit, dataset, contract_pins):
    if "revisionRecordSha256" not in dataset:
        return {}
    relative = f"datasets/{dataset['scale']}/v{dataset['revision']}"
    body = git(root, "show", f"{commit}:{relative}/record.json")
    require(sha256(body).hexdigest() == dataset["revisionRecordSha256"], "dataset revision record SHA-256 mismatch")
    evidence = json.loads(body)
    logical = published_manifest(evidence, git(root, "show", f"{commit}:{relative}/manifest.json.gz"),
                                 dataset["scale"], dataset["revision"])
    require(len(contract_pins) == 1, "campaign entries have different contract pins")
    lock = sha256(git(root, "show", f"{commit}:platform/uv.lock")).hexdigest()
    require(dataset["manifestSha256"] == bound_manifest_sha256(logical, next(iter(contract_pins)), lock),
            "dataset manifest differs from its published revision bound to the campaign commit")
    return dataset_projection(evidence)


def dataset_projection(data):
    return redact.project(data, {
        "generatorCommit": redact.GIT, "manifestArchiveSha256": redact.DIGEST,
        "manifestBytes": redact.INT, "manifestArchiveBytes": redact.INT,
        "databaseBytes": redact.INT, "bundleObjectBytes": redact.INT, "bundleTableBytes": redact.INT,
        "referenceInstant": lambda v: v if redact.match(r"[0-9T:Z.-]{20,35}", v) else None,
        "historyStart": lambda v: v if redact.match(r"[0-9T:Z.-]{20,35}", v) else None,
        "generatorSources": lambda v: redact.mapping(v, r"[a-z0-9_.-]{1,50}", redact.DIGEST),
        "attachmentSizeCounts": lambda v: redact.mapping(v, r"[0-9]{1,10}", redact.INT),
    })


class AttemptEvidence:
    def __init__(self, state, attempt):
        self.directory = state.directory / "attempts" / attempt["id"]
        self.finalized = attempt["finished"] is not None
        self.meta = {}
        self.artifacts = {}
        if self.finalized:
            path = self.directory / "evidence.json"
            check_file(path, json.loads(attempt["evidence"]))
            self.meta = json_file(path)
            require(self.meta["formatVersion"] == VERSION and self.meta["attempt"]["id"] == attempt["id"]
                    and self.meta["campaignId"] == state.manifest["id"]
                    and self.meta["classification"]["attribution"] == attempt["attribution"],
                    "attempt evidence does not match the ledger")
            self.artifacts = self.meta["artifacts"]

    def path(self, relative):
        if relative not in self.artifacts:
            return None
        path = safe_child(self.directory, relative)
        check_file(path, self.artifacts[relative])
        return path

    def read(self, relative):
        return json_file(path) if (path := self.path(relative)) else {}

    def stream(self, name):
        path = self.path(f"{name}.jsonl")
        if path is not None:
            yield from jsonl(path, partial=self.meta["classification"]["observed"] == "incomplete")


def accounted_slots(trace, counts):
    for row in trace:
        if row.outcome in (0, 1, 2):
            counts[("unobserved", "vuDrops", "deadlineDrops")[row.outcome]] += 1
        else:
            complete = row.observed and row.complete and row.send and row.receive
            counts["completed" if complete else "interrupted"] += 1
            counts["correct"] += row.correct
        yield row


def time_phase(base, attempt, identity, ordinal, *, duration=None, start=None, finish=None, detail=None):
    return base | {
        "attemptId": attempt, "id": identity, "ordinal": ordinal, "rate": None, "counts": EMPTY_COUNTS,
        "coverage": "complete" if duration is not None or detail else "missing",
        "durationSeconds": duration, "utcAnchorUnixNS": start, "finishedUnixNS": finish,
        "foreground": None, "detail": detail or {},
    }


def foreground(data):
    if not data:
        return None
    return {
        **{key: redact.foreground(data[key]) for key in ("pooled", "finalMinute")},
        "minutes": [redact.foreground(row) for row in data["minutes"]],
        "operations": redact.named(data["operations"], redact.BY_NAME, redact.foreground),
    }


class Export:
    def __init__(self, state, root, destination):
        self.state = state
        self.root = root
        self.manifest = state.manifest
        self.shards = Shards(destination)
        self.plan_index = {}
        self.attempt_index = {}
        self.output = {kind: [] for kind in RECORDS}
        self.base = {"formatVersion": VERSION, "campaignId": self.manifest["id"],
                     "profile": self.manifest["profile"], "protocolVersion": self.manifest["protocolVersion"]}
        self.dataset = pick(self.manifest["dataset"], DATASET_FIELDS)
        self.complete = state.milestone("complete")

    def campaign(self, block_ids):
        manifest = self.manifest
        roster = {}
        contract_pins = set()
        for entry, path in manifest["entries"].items():
            expected = f"implementations/{entry.replace('/', '/entries/')}/entry.yaml"
            require(path == expected, "campaign entry manifest path does not match entry ID")
            body = git(self.root, "show", f"{manifest['commit']}:{path}")
            data = YAML(typ="safe").load(body)
            contract_pins.add(data["contract"]["sha256"])
            roster[entry] = {"manifest": path, "manifestSha256": sha256(body).hexdigest(),
                             "pins": redact.entry_pins(data), "review": redact.review_scope(data.get("review")),
                             "sourceRecord": data["sourceRecord"]}
        frozen = {}
        for key, binding in manifest.get("frozen", {}).items():
            entry, allocation = key.rsplit("/", 1)
            path = receipt_path(self.root, entry, manifest["profile"], allocation).relative_to(self.root)
            body = git(self.root, "show", f"{manifest['commit']}:{path}")
            record = json.loads(body)
            require(receipt_format_valid(record) and sha256(body).hexdigest() == binding["receiptSha256"]
                    and redact.frozen(record | {"receiptSha256": binding["receiptSha256"]}) == binding
                    and record["configurationSha256"] == seal(record), "Git frozen configuration receipt differs from the campaign plan")
            frozen[key] = binding
        return self.base | ({"frozen": frozen} if frozen else {}) | {
            "classifierVersion": manifest["classifierVersion"], "startedAt": manifest["createdAt"],
            "finishedAt": self.complete["finishedAt"] if self.complete else None, "seed": manifest["seed"],
            "benchmarkCommit": manifest["commit"], "harnessCommit": manifest["commit"],
            "analysisCommit": checkout_commit(self.root), "dataset": self.dataset, "allocations": manifest["allocations"],
            "datasetEvidence": dataset_provenance(self.root, manifest["commit"], self.dataset, contract_pins),
            "entries": roster, "blocks": block_ids, "referenceHigh": rate(manifest.get("referenceHigh")),
            "pilotLowest": rate(manifest.get("pilotLowest")),
            "calibrationSha256": manifest.get("calibration", {}).get("sha256"),
            "qualification": {key: redact.qualification(value) for key, value in manifest.get("qualified", {}).items()},
        }

    def plan(self, reference, group):
        if not reference:
            return None, None
        path = safe_child(self.state.directory, reference["plan"])
        plan = open_plan(path)
        require(plan["sha256"] == reference["planSha256"], "plan does not match the attempt")
        identity = plan["sha256"]
        if identity not in self.plan_index:
            public = pick(plan, ("sha256", "seed", "workloadRevision", "kind", "contractSha256"))
            public["dataset"] = pick(plan["dataset"], DATASET_FIELDS)
            public["executionGroup"] = group
            public["hasStockProof"] = "stock.json" in plan["files"]
            public["phases"] = [pick(phase, ("id", "rate", "seconds", "slots")) for phase in plan["phases"]]
            names = []
            for phase in plan["phases"]:
                names.extend(self.shards.write(group, "slot-plans", identity, phase["id"], (
                    plan_row(identity, phase["id"], slot)
                    for slot in slots(path, phase, compressed=plan.get("compression") == "gzip")
                )))
            self.plan_index[identity] = public, names
        return path, plan

    def session(self, identity, inputs):
        session = redact.named(inputs.get("session"), SESSION, redact.DIGEST)
        records = {}
        for role, relative, project in (
            ("environmentSha256", "environment.json", environment),
            ("recheckSha256", "calibration/calibration.json", calibration),
        ):
            if role in session:
                path = safe_child(self.state.directory, f"sessions/{identity}/{relative}")
                require(path.is_file() and sha256(path.read_bytes()).hexdigest() == session[role], "session evidence checksum mismatch")
                records[role] = project(json_file(path))
        return session, records

    def attempt(self, condition, attempt, actual_order):
        evidence = AttemptEvidence(self.state, attempt)
        meta = evidence.meta
        inputs = evidence.read("inputs.json")
        plan_path, plan = self.plan(inputs or evidence.read("plan-reference.json"), condition["executionGroup"])
        runner = evidence.read("arrival/attempt.json")
        if runner:
            require(plan and runner["version"] == 1 and runner["attemptId"] == "arrival"
                    and runner["planSha256"] == plan["sha256"], "runner receipt does not match attempt plan")
        summary = meta.get("classification", classify(interrupted=True).record())
        results = pick(summary, classify().record()) | {"reasons": redact.reason_list(summary["reasons"])}
        session, session_records = self.session(attempt["session"], inputs)
        configuration = inputs.get("configuration", {})
        if configuration:
            require(digest(configuration) == inputs["qualification"]["configurationSha256"],
                    "effective inputs differ from the qualifying frozen configuration")
            key = f"{condition['entry']}/{condition['allocation']}"
            require(configuration.get("frozen") == self.manifest.get("frozen", {}).get(key),
                    "attempt frozen configuration differs from the campaign plan")
        identity = attempt["id"]
        phase_records, outcome_names = self.phases(evidence, identity, condition["executionGroup"], plan_path, plan, runner)
        self.attempt_index[identity] = {
            "plan": self.plan_index[plan["sha256"]][1] if plan else [], "outcome": outcome_names,
            "queue": self.shards.write(condition["executionGroup"], "queue-events", identity, None,
                                      queue_rows(identity, evidence.stream)),
            "telemetry": self.shards.write(condition["executionGroup"], "telemetry", identity, None,
                                          telemetry_rows(identity, evidence.stream)),
        }
        self.output["phase"].extend(phase_records)
        return self.base | {
            "id": identity, "conditionId": condition["id"], "replaces": attempt["replaces"],
            "sessionId": attempt["session"], "actualOrder": actual_order, "startedAt": attempt["started"],
            "finishedAt": attempt["finished"], "wallSeconds": meta.get("wallSeconds"), "classification": results,
            "validityInputs": redact.validity(meta.get("validityInputs")), "planSha256": plan["sha256"] if plan else None,
            "phases": [phase["id"] for phase in phase_records], "finalized": evidence.finalized,
            "evidenceSha256": json.loads(attempt["evidence"])["sha256"] if evidence.finalized else None,
            "qualification": redact.qualification(inputs["qualification"]) if "qualification" in inputs else None,
            "configuration": redact.configuration(configuration, inputs.get("provenance", {})) if configuration else {},
            "session": session, "environment": session_records.get("environmentSha256", {}),
            "calibration": session_records.get("recheckSha256", {}),
            "runner": redact.runner(runner),
            "resources": redact.resources(meta.get("resources")), "queue": redact.queue_summary(meta.get("queue")),
            "reconciliation": redact.reconciliation(evidence.read("reconciliation.json")),
            "overload": redact.overload(meta.get("overload")),
        }

    def phases(self, evidence, identity, group, plan_path, plan, runner):
        restore = redact.restore(evidence.read("restore.json"))
        if placement := redact.placement(evidence.read("cgroups-before-warmup.json"), identity):
            restore["placement"] = placement
        phases = [time_phase(self.base, identity, "restore", 0, duration=restore.get("restoreToReadySeconds"), detail=restore)]
        shards = []
        meta = evidence.meta
        observed_phase = index_unique(runner.get("phases", []), lambda p: p["id"])
        for spec in plan["phases"] if plan else ():
            phase = spec["id"]
            has_trace = evidence.path(f"arrival/{phase}.wbslots") is not None
            path = evidence.directory / "arrival" if has_trace else evidence.directory / ".no-trace"
            try:
                trace = Trace(path, spec, allow_partial=meta["classification"]["observed"] == "incomplete" if meta else False)
            except ValueError:
                require(meta["classification"]["observed"] == "incomplete", "finalized trace is malformed")
                trace = Trace(evidence.directory / ".no-trace", spec)
            counts = EMPTY_COUNTS.copy()
            counts["scheduled"] = trace.count
            if trace.anchor:
                shards.extend(self.shards.write(group, "slot-outcomes", identity, phase, (
                    observation_row(identity, phase, row) for row in accounted_slots(trace, counts) if row.outcome
                )))
            else:
                counts["unobserved"] = spec["slots"]
            receipt = observed_phase.get(phase, {})
            if receipt:
                require(receipt["scheduled"] == spec["slots"] and receipt["counts"] == {
                    key: val for key, val in counts.items() if key != "scheduled"
                } and receipt["utcAnchorUnixNS"] == trace.anchor, "runner counts differ from native trace")
            phases.append(self.base | {
                "attemptId": identity, "id": phase, "ordinal": len(phases), "rate": spec["rate"],
                "durationSeconds": spec["seconds"], "utcAnchorUnixNS": trace.anchor or None,
                "finishedUnixNS": trace.anchor + trace.elapsed if trace.anchor and trace.elapsed else None,
                "coverage": ("missing" if not trace.anchor else "partial" if counts["unobserved"] or counts["interrupted"]
                             else "complete"),
                "counts": counts, "foreground": foreground(meta.get("phases", {}).get(phase)),
                "detail": redact.phase_detail(receipt),
            })
        boundaries = meta.get("phaseBoundaries", {})
        start, finish = boundaries.get("drainStartUnixNS"), boundaries.get("drainEndUnixNS")
        phases.append(time_phase(self.base, identity, "drain", len(phases), start=start, finish=finish,
                                 duration=(finish - start) / 1e9 if start is not None and finish is not None else None))
        detail = redact.teardown(evidence.read("teardown.json"))
        if placement := redact.placement(evidence.read("cgroups-before-teardown.json"), identity):
            detail["placement"] = placement
        phases.append(time_phase(self.base, identity, "teardown", len(phases), detail=detail))
        return phases, shards

    def run(self):
        schedule = [dict(row) for row in self.state.db.execute("SELECT * FROM schedule ORDER BY id")]
        attempts = defaultdict(list)
        for order, row in enumerate(self.state.db.execute("SELECT * FROM attempts ORDER BY rowid"), 1):
            attempts[row["slot"]].append((order, dict(row)))
        blocks = {row["id"]: row for row in self.manifest["blocks"]}
        if any(row["block"] == 0 for row in schedule):
            blocks[0] = {"seed": blocks[1]["seed"], "entries": sorted(self.manifest["entries"])}
        stock = {row["block"]: row for row in self.state.milestone("stock") or []}
        self.output["campaign"] = [self.campaign(sorted(blocks))]
        for identity, block in sorted(blocks.items()):
            limit = stock.get(identity)
            self.output["block"].append(self.base | {
                "id": identity, "workloadSeed": block["seed"], "entries": block["entries"],
                "limits": {key: rate(limit[key]) for key in ("generator", "stock", "effective")} if limit else None,
                "conditions": [slot["id"] for slot in schedule if slot["block"] == identity],
            })
        for slot in schedule:
            condition = self.base | {
                "id": slot["id"], "blockId": slot["block"], "executionGroup": slot["pass"], "entry": slot["entry"],
                "allocation": slot["allocation"], "dataset": self.dataset, "workloadRevision": 1,
                "offeredRate": rate(slot["rate"] or None), "plannedOrder": slot["id"], "skipReason": slot["skip"],
                "attempts": [attempt["id"] for _, attempt in attempts[slot["id"]]],
            }
            self.output["condition"].append(condition)
            self.output["attempt"].extend(self.attempt(condition, attempt, order)
                                          for order, attempt in attempts[slot["id"]])
        for kind, rows in self.output.items():
            for row in rows:
                validate(kind, row)
            write_json(self.shards.directory / f"{kind}.json", rows)
        plans = {"formatVersion": VERSION, "plans": [plan for plan, _ in self.plan_index.values()]}
        index = {"formatVersion": VERSION, "attempts": self.attempt_index}
        write_json(self.shards.directory / "plans.json", validate("plans", plans))
        write_json(self.shards.directory / "attempt-index.json", validate("attempt-index", index))
        return self.output, self.shards.coverage


def export(root, campaign, destination):
    with open_state(campaign) as state:
        # Snapshot the ledger without reserving or changing runtime state.
        state.db.execute("PRAGMA query_only=ON")
        state.db.execute("BEGIN")
        return Export(state, root, destination).run()
