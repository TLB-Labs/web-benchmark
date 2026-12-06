"""Validate references, coverage, accounting and summaries from public bytes."""

from collections import Counter, defaultdict
import json

from wb.benchmark.observations import NS, Observation
from wb.benchmark.schedule import BY_NAME, Phase, rate_tenths
from wb.campaign.measurement import Foreground
from wb.campaign.protocol import BLOCKS, classify, high_reference_rate, replacement_allowed
from wb.deployment.evidence import campaign_context
from wb.results import redact
from wb.results.compute import sizing_evidence
from wb.results.export import calibration, dataset_projection, environment
from wb.results.format import PHASES, RECORDS, rate, check_file, index_unique, json_file, require, validate
from wb.results.samples import SCHEMAS, cgroup_values, observation, queue_values, read_rows, service_values



def reference_rates(campaign):
    return ("10", "50", None if campaign["referenceHigh"] in (None, "0") else campaign["referenceHigh"])

def records(directory):
    result = {}
    for kind in RECORDS:
        rows = json_file(directory / f"{kind}.json")
        require(isinstance(rows, list), "expected a list of result records")
        for row in rows:
            validate(kind, row)
        result[kind] = rows
    return result


def coverage(rows, descriptor):
    spec = descriptor["coverage"]
    first = last = None
    number = 0
    for row in rows:
        ordinal = row["ordinal"]
        require(type(ordinal) is int and ordinal >= 0 and (last is None or ordinal > last),
                "duplicate or unordered sample key")
        first = ordinal if first is None else first
        last = ordinal
        number += 1
        yield row
    require((first, last, number) == (spec["first"], spec["last"], spec["rows"]),
            "sample key coverage differs from descriptor")


class Bundle:
    def __init__(self, directory, assets):
        self.directory = directory
        self.assets = index_unique(assets, lambda row: row["name"])
        self.records = records(directory)
        self.blocks = index_unique(self.records["block"], lambda row: row["id"])
        self.conditions = index_unique(self.records["condition"], lambda row: row["id"])
        self.attempts = index_unique(self.records["attempt"], lambda row: row["id"])
        self.phases = index_unique(self.records["phase"], lambda row: (row["attemptId"], row["id"]))
        self.plans = index_unique(validate("plans", json_file(directory / "plans.json"))["plans"], lambda row: row["sha256"])
        self.index = validate("attempt-index", json_file(directory / "attempt-index.json"))["attempts"]
        require(len(self.records["campaign"]) == 1, "expected exactly one campaign")
        self.campaign = self.records["campaign"][0]
        self.tables = defaultdict(list)
        self.sizing = {}
        roles = Counter()
        for asset in assets:
            role = asset["role"]
            roles[role] += 1
            if role in SCHEMAS:
                spec = asset.get("coverage", {})
                require(spec.get("table") == role, "sample artifact must describe its table and coverage")
                self.tables[role, spec["owner"], spec["phase"]].append(asset)
            else:
                require("coverage" not in asset and asset["name"] == f"{role}.json", "unexpected JSON artifact descriptor")
        require(all(roles[role] == 1 for role in (*RECORDS, "plans", "attempt-index", "summary")),
                "missing JSON artifact descriptor")
        require(all(roles[role] <= 1 for role in ("gates", "prices", "deployment")), "duplicate inputs")
        deployment = json_file(directory / "deployment.json") if roles["deployment"] else []
        require(isinstance(deployment, list), "expected a list of deployment records")
        self.deployment_context = campaign_context(self.campaign, deployment)
        self.deployment = index_unique(deployment, lambda row: row["entry"])

    def stream(self, table, owner, phase=None):
        last = -1
        for descriptor in sorted(self.tables.get((table, owner, phase), []), key=lambda row: row["coverage"]["first"]):
            require(descriptor["coverage"]["first"] > last, "overlapping Parquet key coverage")
            last = descriptor["coverage"]["last"]
            yield from coverage(read_rows(self.directory / descriptor["name"], descriptor), descriptor)

    def names(self, table, owner, phases):
        return [
            row["name"] for phase in phases
            for row in sorted(self.tables.get((table, owner, phase), []), key=lambda row: row["coverage"]["first"])
        ]

    def validate_records(self):
        campaign = self.campaign
        require(list(sorted(self.blocks)) == campaign["blocks"], "campaign block references do not match")
        require(dataset_projection(campaign["datasetEvidence"]) == campaign["datasetEvidence"],
                "dataset provenance contains fields outside the publication allowlist")
        for records_list in self.records.values():
            for row in records_list:
                require(all(row[key] == campaign[key] for key in ("campaignId", "profile", "protocolVersion")),
                        "record belongs to another campaign or protocol")
        if "frozen" in campaign:
            require(campaign["frozen"].keys() == {f"{entry}/{allocation}" for entry in campaign["entries"]
                                                   for allocation in campaign["allocations"]},
                    "frozen configuration coverage differs from the campaign roster")
        require(set(self.index) == set(self.attempts), "attempt index coverage does not match attempts")
        ids = sorted(self.conditions)
        require(ids == list(range(1, len(ids) + 1)), "condition order contains gaps")
        orders = sorted(attempt["actualOrder"] for attempt in self.attempts.values())
        require(orders == list(range(1, len(orders) + 1)), "attempt order contains gaps")
        for entry, record in campaign["entries"].items():
            require(record["manifest"] == f"implementations/{entry.replace('/', '/entries/')}/entry.yaml",
                    "entry manifest reference does not match entry ID")
            require(redact.entry_pins(record["pins"]) == record["pins"]
                    and redact.review_scope(record["review"]) == record["review"],
                    "entry pins or review fields fall outside the publication allowlist")
        block_conditions = defaultdict(list)
        condition_attempts = defaultdict(list)
        attempt_phases = defaultdict(list)
        for phase in sorted(self.phases.values(), key=lambda row: row["ordinal"]):
            attempt_phases[phase["attemptId"]].append(phase)
        for attempt in sorted(self.attempts.values(), key=lambda row: row["actualOrder"]):
            condition_attempts[attempt["conditionId"]].append(attempt)
        require(attempt_phases.keys() <= self.attempts.keys() and condition_attempts.keys() <= self.conditions.keys(),
                "orphan phase or attempt")
        pilot = campaign.get("pilotLowest")
        expected_high = high_reference_rate(rate_tenths(pilot) if pilot and pilot != "0" else None)
        require(campaign["referenceHigh"] in ((None, "0") if not expected_high else (rate(expected_high),)),
                "high reference rate differs from the recorded pilot input")
        references = set(reference_rates(campaign))
        conditions = set()
        for row in sorted(self.conditions.values(), key=lambda row: row["plannedOrder"]):
            key = tuple(row[name] for name in ("executionGroup", "blockId", "entry", "allocation", "offeredRate"))
            require(key not in conditions, "duplicate scheduled condition")
            conditions.add(key)
            require(row["plannedOrder"] == row["id"] and row["entry"] in campaign["entries"]
                    and row["allocation"] in campaign["allocations"] and row["dataset"] == campaign["dataset"]
                    and row["blockId"] in self.blocks and row["entry"] in self.blocks[row["blockId"]]["entries"]
                    and (row["executionGroup"] in ("search", "calibration")) == (row["blockId"] == 0),
                    "condition references inconsistent campaign inputs")
            if row["executionGroup"] == "reference":
                require(row["allocation"] == "baseline" and row["offeredRate"] in references
                        and (row["offeredRate"] is not None or row["skipReason"] == "high-rate-unavailable"),
                        "condition differs from the fixed baseline reference rates")
            block_conditions[row["blockId"]].append(row["id"])
            attempts = condition_attempts[row["id"]]
            require([attempt["id"] for attempt in attempts] == row["attempts"] and len(attempts) <= 2
                    and (not row["skipReason"] or not attempts), "condition attempt coverage is inconsistent")
            if attempts:
                original = attempts[0]
                require(original["replaces"] is None, "original attempt cannot replace another")
                if len(attempts) == 2:
                    require(attempts[1]["replaces"] == original["id"] and original["finalized"]
                            and replacement_allowed([original["classification"]["attribution"]]), "ineligible replacement attempt")
            for attempt in attempts:
                self.validate_attempt(attempt, row, attempt_phases[attempt["id"]])
        for identity, block in self.blocks.items():
            require(block_conditions[identity] == block["conditions"] and set(block["entries"]) == set(campaign["entries"])
                    and 0 <= identity <= BLOCKS, "block coverage does not match the campaign")
            if limits := block["limits"]:
                require(rate_tenths(limits["effective"]) == min(rate_tenths(limits["generator"]), rate_tenths(limits["stock"])),
                        "block ceiling accounting differs")
        expected_plans = {attempt["planSha256"] for attempt in self.attempts.values() if attempt["planSha256"]}
        require(expected_plans == self.plans.keys(), "orphan or missing plan")

    def validate_attempt(self, attempt, condition, phases):
        classification = attempt["classification"]
        configuration = attempt["configuration"]
        require(not configuration or redact.configuration(configuration | {"resolvedManifest": configuration},
                                                          configuration) == configuration,
                "configuration contains fields outside the publication allowlist")
        projections = {
            "environment": environment, "calibration": calibration, "runner": redact.runner,
            "queue": redact.queue_summary, "resources": redact.resources, "reconciliation": redact.reconciliation,
            "overload": redact.overload, "validityInputs": redact.validity,
        }
        require(all(project(attempt[key]) == attempt[key] for key, project in projections.items())
                and redact.reason_list(classification["reasons"]) == classification["reasons"],
                "attempt contains fields outside the publication allowlist")
        require(attempt["finalized"] == (attempt["finishedAt"] is not None)
                == (attempt["evidenceSha256"] is not None), "attempt finalization fields disagree")
        if not attempt["finalized"]:
            require(classification["attribution"] == "interrupted" and classification["observed"] == "incomplete",
                    "unfinalized attempt must be incomplete")
        if attempt["validityInputs"] is not None:
            expected = classify(**attempt["validityInputs"]).record()
            expected["reasons"] = list(expected["reasons"])
            require(classification == expected, "recorded classification differs from classifier v1")
        else:
            incomplete = classify(interrupted=True) if classification["attribution"] == "interrupted" else classify(
                invalid=classification["reasons"],
            )
            expected = incomplete.record()
            expected["reasons"] = list(expected["reasons"])
            require(classification == expected and incomplete.observed == "incomplete",
                    "measurement eligibility requires classifier inputs")
        if configuration:
            key = f"{condition['entry']}/{condition['allocation']}"
            require(configuration.get("frozen") == self.campaign.get("frozen", {}).get(key),
                    "attempt frozen configuration differs from the campaign")
        if attempt["qualification"] is not None:
            require(attempt["qualification"] == self.campaign["qualification"].get(
                f"{condition['entry']}/{condition['allocation']}"), "attempt qualification differs from the campaign")
        plan = self.plans.get(attempt["planSha256"])
        require(plan is not None or attempt["planSha256"] is None, "attempt refers to an unknown plan")
        workload_phases = [row["id"] for row in plan["phases"]] if plan else []
        if plan:
            require(plan["seed"] == self.blocks[condition["blockId"]]["workloadSeed"]
                    and all(self.campaign["dataset"].get(key) == value for key, value in plan["dataset"].items())
                    and plan["workloadRevision"] == condition["workloadRevision"]
                    and plan["contractSha256"] == self.campaign["entries"][condition["entry"]]["pins"]["contract"]["sha256"],
                    "plan scope differs from the condition")
            if condition["executionGroup"] != "overload":
                require(plan["phases"][-1]["id"] == "hold" and plan["phases"][-1]["rate"] == condition["offeredRate"],
                        "hold schedule differs from the condition")
        require(attempt["phases"] == [row["id"] for row in phases] == ["restore", *workload_phases, "drain", "teardown"]
                and [row["ordinal"] for row in phases] == list(range(len(phases))), "attempt phase coverage differs")
        for phase in phases:
            detail = phase["detail"]
            project = {"restore": redact.restore, "drain": lambda _: {},
                       "teardown": lambda value: redact.teardown(value, public=True)}.get(phase["id"], redact.phase_detail)
            projected = project(detail)
            if phase["id"] in ("restore", "teardown") and "placement" in detail:
                projected["placement"] = redact.placement(detail["placement"])
            require(projected == detail, "phase detail contains fields outside the publication allowlist")
            if phase["id"] not in PHASES:
                require(not any(phase["counts"].values()) and phase["rate"] is None and phase["foreground"] is None
                        and phase["coverage"] in ("complete", "missing", "not-applicable"),
                        "non-workload phase contains arrival samples")
            if phase["finishedUnixNS"] is not None:
                require(phase["utcAnchorUnixNS"] is not None and phase["finishedUnixNS"] >= phase["utcAnchorUnixNS"],
                        "phase time boundaries are out of order")
        if attempt["validityInputs"] and classification["observed"] != "incomplete":
            has_drops = any(row["counts"]["vuDrops"] or row["counts"]["deadlineDrops"] for row in phases)
            require(attempt["validityInputs"].get("drops", False) == has_drops,
                    "classifier drop input differs from phase counts")

    def validate_samples(self):
        accounted = set()
        for identity, plan in self.plans.items():
            require(len({phase["id"] for phase in plan["phases"]}) == len(plan["phases"]),
                    "duplicate plan phase")
            for phase in plan["phases"]:
                tenths = rate_tenths(phase["rate"])
                require(phase["slots"] == Phase(phase["id"], tenths, phase["seconds"]).count,
                        "plan slot count differs from the offered schedule")
                table = ("slot-plans", identity, phase["id"])
                accounted.add(table)
                count = 0
                for ordinal, row in enumerate(self.stream(*table)):
                    require(row["ordinal"] == ordinal and row["operation"] in BY_NAME and row["role"] in redact.ROLES
                            and row["guard"] in redact.GUARDS and row["expectedStatus"] == BY_NAME[row["operation"]].status
                            and row["organisationSize"] in ("local", "established", "largest")
                            and all(type(row[key]) is int and row[key] > 0 for key in ("organisationId", "membershipId", "userId")),
                            "invalid public slot plan row")
                    inputs = json.loads(row["inputs"])
                    require(isinstance(inputs, dict) and redact.plan_inputs(inputs) == inputs,
                            "invalid public slot input projection")
                    count += 1
                require(count == phase["slots"], "plan slot coverage differs from the schedule")
                self.check_group(table, plan["executionGroup"])
        for identity, attempt in self.attempts.items():
            plan = self.plans.get(attempt["planSha256"])
            phases = [row["id"] for row in plan["phases"]] if plan else []
            expected = {
                "plan": self.names("slot-plans", attempt["planSha256"], phases),
                "outcome": self.names("slot-outcomes", identity, phases),
                "telemetry": self.names("telemetry", identity, [None]),
                "queue": self.names("queue-events", identity, [None]),
            }
            require(expected == self.index[identity], "attempt index differs from shard coverage")
            group = self.conditions[attempt["conditionId"]]["executionGroup"]
            for phase in plan["phases"] if plan else ():
                table = ("slot-outcomes", identity, phase["id"])
                accounted.add(table)
                self.check_group(table, group)
                self.validate_outcomes(attempt, phase, table)
            for role in ("telemetry", "queue-events"):
                table = (role, identity, None)
                accounted.add(table)
                self.check_group(table, group)
                self.validate_stream(attempt, table)
        require(self.tables.keys() <= accounted, "orphan sample shard")

    def check_group(self, table, expected):
        require(all(row["coverage"]["executionGroup"] == expected for row in self.tables.get(table, [])),
                "shard partition differs from execution group")

    def validate_stream(self, attempt, table):
        role = table[0]
        condition = self.conditions[attempt["conditionId"]]
        flags = attempt["classification"]
        measure = (role == "telemetry" and condition["executionGroup"] == "reference"
                   and flags["determinate"] and flags["observed"] == "pass"
                   and flags["resource_medians"] and flags["memory_peak"])
        samples = []
        for ordinal, row in enumerate(self.stream(*table)):
            value = json.loads(row["values"])
            require(row["ordinal"] == ordinal and isinstance(value, dict), "invalid telemetry or queue sample")
            kind = row["kind"]
            if role == "telemetry":
                transform = {"cgroups": lambda row: cgroup_values(row, public=True), "services": service_values}.get(kind)
                require(transform is not None and transform(value) == value and row["utcUnixNS"] > 0,
                        "unrecognised telemetry kind or fields")
                if measure and kind == "cgroups":
                    app = value.get("groups", {}).get("application", {})
                    used = app.get("cpu", {}).get("usage_usec")
                    offset = row["offsetUS"]
                    remainder = row["offsetNSRemainder"]
                    fields = (offset, remainder, used, app.get("memoryPeakBytes"), app.get("memoryCurrentBytes"))
                    require(all(type(field) is int and field >= 0 for field in fields) and remainder < 1000,
                            "incomplete cgroup sizing evidence")
                    monotonic = offset * 1000 + remainder
                    require((not samples and monotonic == 0) or (samples and monotonic > samples[-1]["offsetNS"]
                            and used >= samples[-1]["cpuUS"] and app["memoryPeakBytes"] >= samples[-1]["peakBytes"]),
                            "cgroup sizing evidence is out of order")
                    samples.append({"ordinal": ordinal, "utcNS": row["utcUnixNS"], "offsetNS": monotonic,
                                    "cpuUS": used, "peakBytes": app["memoryPeakBytes"],
                                    "currentBytes": app["memoryCurrentBytes"]})
            elif kind == "depth":
                require(queue_values(value) == value and row["phase"] is None and row["slot"] is None
                        and row["utcUnixNS"] > 0, "invalid queue depth row")
            else:
                phase = self.phases.get((attempt["id"], row["phase"]))
                require(kind in ("job-observed", "job-unfinished", "committed-effect", "file-absent") and phase is not None
                        and type(row["slot"]) is int and 0 <= row["slot"] < phase["counts"]["scheduled"],
                        "queue event does not reference a planned slot")
                transforms = {
                    "job-observed": {"job": redact.choose(*redact.QUEUE_KINDS), "latencyNS": redact.INT},
                    "job-unfinished": {"job": redact.choose("fileDeletion"), "latencyLowerBoundNS": redact.INT},
                    "committed-effect": {"effect": redact.choose(*redact.EFFECT_KINDS),
                                         "committed": redact.BOOL, "response": redact.choose(
                                             "accepted", "expected_rejection", "incorrect")},
                    "file-absent": {"dueUnixNS": redact.INT},
                }
                require(redact.project(value, transforms[kind]) == value and value.keys() == transforms[kind].keys(),
                        "unknown queue evidence field")
        if measure:
            identity = attempt["id"]
            hold = self.phases.get((identity, "hold"), {})
            drain = self.phases.get((identity, "drain"), {})
            evidence = sizing_evidence(samples, hold.get("utcAnchorUnixNS"), drain.get("finishedUnixNS"))
            if evidence is not None:
                self.sizing[identity] = evidence

    def validate_outcomes(self, attempt, spec, table):
        phase = self.phases[attempt["id"], spec["id"]]
        planned = spec["slots"]
        tenths = rate_tenths(spec["rate"])
        require(phase["rate"] == spec["rate"] and phase["durationSeconds"] == spec["seconds"],
                "attempt phase schedule differs from the plan")
        counts = Counter({"scheduled": planned, "unobserved": planned})
        outcomes = self.stream(*table)
        if phase["foreground"] is None:
            for row in outcomes:
                check_outcome(row, planned, tenths, counts)
        else:
            current = next(outcomes, None)
            pooled, final = Foreground(), Foreground()
            minutes, operations = defaultdict(Foreground), defaultdict(Foreground)
            for plan_row in self.stream("slot-plans", attempt["planSha256"], spec["id"]):
                ordinal = plan_row["ordinal"]
                if current is not None and current["ordinal"] == ordinal:
                    slot = check_outcome(current, planned, tenths, counts)
                    current = next(outcomes, None)
                else:
                    slot = Observation(ordinal, ordinal * 10 * NS // tenths, *([0] * 15))
                pooled.add(slot)
                if slot.due >= max(0, spec["seconds"] - 60) * NS:
                    final.add(slot)
                minutes[slot.due // (60 * NS)].add(slot)
                operations[plan_row["operation"]].add(slot)
            require(current is None, "observation does not join to its plan")
            rebuilt = {
                "pooled": redact.foreground(pooled.record()), "finalMinute": redact.foreground(final.record()),
                "minutes": [redact.foreground(metric.record()) for metric in minutes.values()],
                "operations": {name: redact.foreground(metric.record()) for name, metric in operations.items()},
            }
            require(rebuilt == phase["foreground"], "foreground summary differs from raw sample evidence")
        require(all(counts[key] == value for key, value in phase["counts"].items()), "slot accounting differs from phase record")
        expected_coverage = ("missing" if phase["utcAnchorUnixNS"] is None
                             else "partial" if counts["unobserved"] or counts["interrupted"] else "complete")
        require(phase["coverage"] == expected_coverage and
                (phase["utcAnchorUnixNS"] is not None or counts["unobserved"] == planned),
                "slot coverage disagrees with trace availability")


def check_outcome(row, planned, tenths, counts):
    slot = observation(row)
    require(slot.outcome != 0 and 0 <= slot.ordinal < planned and slot.due == slot.ordinal * 10 * NS // tenths,
            "slot observation is unobserved or outside the plan")
    counts["unobserved"] -= 1
    if slot.outcome in (1, 2):
        counts[{1: "vuDrops", 2: "deadlineDrops"}[slot.outcome]] += 1
    else:
        counts["completed" if slot.observed and slot.complete and slot.send and slot.receive else "interrupted"] += 1
        counts["correct"] += slot.correct
    return slot


def verify_bundle(directory, descriptors, *, staged=False):
    for asset in descriptors:
        check_file(directory / asset["name"], asset, staged=staged)
    bundle = Bundle(directory, descriptors)
    bundle.validate_records()
    bundle.validate_samples()
    return bundle
