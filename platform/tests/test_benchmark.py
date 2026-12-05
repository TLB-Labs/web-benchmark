from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator
from ruamel.yaml import YAML

from wb.benchmark import calibration
from wb.benchmark.catalog import Organisation
from wb.benchmark.observations import HEADER, NS, RECORD, Trace
from wb.benchmark.plan_io import open_plan, runner_plan, seal, slots
from wb.benchmark.planner import Planner, StockError
from wb.benchmark.reconcile import Evidence, Reconciliation
from wb.benchmark.schedule import OPERATIONS, Phase, phases, requirements, schedule
from wb.benchmark.stock import guarded_supply
from wb.benchmark.tokens import install_block, read_block, write_block

ROOT = Path(__file__).resolve().parents[2]


def test_calibration_waits_for_plan_staging_load_to_decay(monkeypatch):
    busy_history = {"idle": False, "top": []}
    idle = {"idle": True, "top": []}
    samples = iter([busy_history, idle])
    delays = []
    monkeypatch.setattr(calibration, "load_observation", lambda: next(samples))
    monkeypatch.setattr(calibration.time, "sleep", delays.append)

    assert calibration.idle_after_staging() == idle
    assert delays == [5]


def test_calibration_returns_observed_competing_activity_immediately(monkeypatch):
    busy = {"idle": False, "top": [{"cpuPercent": 25.0}]}
    delays = []
    monkeypatch.setattr(calibration, "load_observation", lambda: busy)
    monkeypatch.setattr(calibration.time, "sleep", delays.append)

    assert calibration.idle_after_staging() == busy
    assert not delays


def synthetic_catalog(zone_name="Europe/London"):
    orgs = {}
    sizes = defaultdict(list)
    assets = {}
    for org_id, size in enumerate(("local", "established", "largest"), 1):
        org = Organisation({"id": org_id, "zone": zone_name}, size)
        orgs[org_id] = org
        sizes[size].append(org)
        identity_base = org_id * 10000
        rows = org.records
        for index, role in enumerate(("Administrator", "Manager", "Technician", "Viewer"), 1):
            identity = identity_base + index
            rows["roles"][identity] = {"name": role}
            rows["memberships"][identity] = {
                "id": identity, "user": identity, "role": identity, "state": "active",
            }
        manager, technician = identity_base + 2, identity_base + 3
        customer = identity_base + 6
        rows["customers"][customer] = {"id": customer, "name": "Oak Street Library", "state": "active"}
        for index in range(960):
            order = identity_base + 100 + index
            project = identity_base + 100
            # Each tight project has two drafts, each estimated at 100 with
            # 150 of headroom. Independent approvals draw from other projects.
            if index >= 900:
                project += 1 + (index - 900) // 2
            state = ("draft", "approved", "in_progress", "in_progress", "completed",
                     "in_progress", "closed", "draft")[index % 8] if index < 900 else "draft"
            task_state = ("to_do", "to_do", "done", "in_progress", "done",
                          "blocked", "done", "to_do")[index % 8] if index < 900 else "to_do"
            rows["projects"][project] = {"id": project, "name": "Legal project", "budget": 10000000 if index < 900 else 150,
                                         "customer": customer, "state": "active"}
            rows["work_orders"][order] = {
                "id": order, "organisation": org_id, "title": f"Repair panels at site {index}", "due": None,
                "priority": "normal", "state": state, "version": 3, "number": index + 1,
                "owner": manager, "project": project, "approved": state != "draft",
                "closed": "2025-12-22 13:00:00+00" if state == "closed" else None,
            }
            task = order + 1500
            rows["tasks"][task] = {
                "id": task, "order": order, "assignee": technician, "state": task_state, "minutes": 60,
                "title": "Check the fittings", "position": 1, "rate": 100, "start": None, "end": None, "version": 3,
            }
        for index in range(40):
            identity = identity_base + 4000 + index
            key = f"attachment-{identity}"
            rows["attachments"][identity] = {
                "id": identity, "order": identity_base + 100 + index, "project": None, "task": None,
                "key": key, "filename": "notes.txt",
            }
            assets[key] = {"key": key, "sizeBytes": 5, "sha256": sha256(b"notes").hexdigest(), "mediaType": "text/plain"}
            for recipient in range(1, 5):
                notification = identity * 4 + recipient
                rows["notifications"][notification] = {
                    "id": notification, "recipient": identity_base + recipient, "read": None,
                }
        org.index()
    return SimpleNamespace(orgs=orgs, by_size=sizes, objects=assets)


def test_balanced_groups_and_conflict_rotation():
    phase = Phase("hold", 1000, 31)
    arrivals = list(schedule(72, phase))
    assert arrivals == list(schedule(72, phase))
    for start in range(0, 3000, 200):
        group = arrivals[start:start + 200]
        assert Counter(slot.operation.name for slot in group) == {op.name: op.count for op in OPERATIONS}
        assert Counter(slot.size for slot in group) == {"local": 110, "established": 60, "largest": 30}
    pairs = [slot for slot in arrivals if slot.pair is not None]
    assert [slot.guard for slot in pairs[::2]] == ["stale_version", "schedule_overlap", "budget_exceeded"]
    for left, right in zip(pairs[::2], pairs[1::2], strict=True):
        assert (left.pair, left.leg, right.ordinal) == (right.pair, 0, left.ordinal + 1)
        assert left.size == right.size
    assert len(arrivals) == phase.count
    assert arrivals != list(schedule(72, Phase("warmup", phase.tenths, phase.seconds)))


@pytest.mark.parametrize("parent_kind", ("order", "task"))
def test_attachment_deletion_excludes_parents_reserved_for_sign_off(parent_kind):
    catalog = synthetic_catalog()
    org = catalog.by_size["local"][0]
    attachment = next(row for row in org.stock["deletable_attachment"]
                      if org.records["work_orders"][row["order"]]["state"] == "completed")
    order = attachment["order"]
    if parent_kind == "task":
        attachment = attachment | {"order": None, "task": org.tasks[order][0]["id"]}
    org.stock["deletable_attachment"] = [attachment]
    slot = next(row for row in schedule(72, Phase("hold", 1000, 10))
                if row.operation.name == "deleteAttachment")
    planner = Planner(catalog, 72)
    planner.closing[org.id].add(order)

    assert planner.reserve_in_org(org, "hold", slot, planner.random("hold", slot)) is None
    assert planner.deleted == set()

    planner.closing[org.id].clear()
    selected, = planner.reserve_in_org(org, "hold", slot, planner.random("hold", slot))
    assert selected["effect"]["id"] == str(attachment["id"])


def test_sealed_plan_validates_contract_and_stock(tmp_path):
    catalog = synthetic_catalog("America/Los_Angeles")
    attempt = phases(1000, seconds=31, warm_seconds=2)

    def plan(path, *, compress=False):
        planner = Planner(catalog, 72)
        planner.plan(attempt)
        return seal(ROOT, path, 72, {"revision": 1}, attempt, planner.slots, compress=compress)

    first = tmp_path / "first"
    manifest = plan(first)
    assert manifest == plan(tmp_path / "second")
    assert manifest == open_plan(first)
    compact = tmp_path / "compact"
    compressed = plan(compact, compress=True)
    assert compressed == open_plan(compact) == manifest | {"compression": "gzip"}
    for phase in manifest["phases"]:
        assert list(slots(compact, phase, compressed=True)) == list(slots(first, phase))
    with runner_plan(compact, compressed, tmp_path) as staged:
        assert open_plan(staged) == manifest
        for name in manifest["files"]:
            assert (staged / name).read_bytes() == (first / name).read_bytes()
    assert not staged.exists()
    (compact / "hold.jsonl.gz").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="invalid compressed plan artifact"):
        open_plan(compact)
    spec = YAML(typ="safe").load((ROOT / "contract/openapi.yaml").read_text())
    schema = {}
    for path in spec["paths"].values():
        for action in path.values():
            if not isinstance(action, dict) or "operationId" not in action:
                continue
            body = action.get("requestBody", {})
            if "$ref" in body:
                body = spec["components"]["requestBodies"][body["$ref"].split("/")[-1]]
            payload = body.get("content", {}).get("application/json")
            if payload:
                schema[action["operationId"]] = Draft202012Validator({
                    "components": spec["components"], **payload["schema"],
                })
    rows = [json.loads(line) for line in (first / "hold.jsonl").read_text().splitlines()]
    assert set(row["operation"] for row in rows) == {op.name for op in OPERATIONS}
    for row in rows:
        if "body" in row:
            schema[row["operation"]].validate(row["body"])
        assert "password" not in row and "accessToken" not in row
    pairs = [row for row in rows if "conflict" in row]
    stale, overlap, budget = [pairs[i:i + 2] for i in (0, 2, 4)]
    assert stale[0]["body"]["version"] == stale[1]["body"]["version"]
    assert stale[0]["body"]["title"] != stale[1]["body"]["title"]
    assert overlap[0]["path"] != overlap[1]["path"]
    for field in ("assigneeId", "scheduledStart", "scheduledEnd"):
        assert overlap[0]["body"][field] == overlap[1]["body"][field]
    for leg in overlap:
        for field in ("scheduledStart", "scheduledEnd"):
            supplied = leg["body"][field]
            expected = leg["check"][field]
            assert supplied.endswith("-08:00") and expected.endswith("Z")
            assert datetime.fromisoformat(supplied) == datetime.fromisoformat(expected)
            assert leg["effect"]["after"][field] == expected
    left, right = (int(row["effect"]["id"]) for row in budget)
    org = catalog.orgs[int(budget[0]["organisationId"])]
    assert 0 < org.value[left] <= org.headroom(org.records["work_orders"][left]["project"])
    assert org.value[left] + org.value[right] > org.headroom(org.records["work_orders"][left]["project"])
    deleted = {row["effect"]["objectKey"] for row in rows if row["operation"] == "deleteAttachment"}
    assert deleted.isdisjoint(row["download"]["key"] for row in rows if "download" in row)

    with (first / "warmup.jsonl").open("a") as target:
        target.write("{}\n")
    with pytest.raises(ValueError, match="differs from the seal"):
        open_plan(first)


def test_insufficient_stock_has_actionable_evidence():
    catalog = synthetic_catalog()
    for org in catalog.orgs.values():
        org.stock["budget_exceeded"].clear()
    attempt = [Phase("hold", 1000, 30)]
    with pytest.raises(StockError) as raised:
        Planner(catalog, 72).plan(attempt)
    assert raised.value.evidence["guard"] == "budget_exceeded"
    assert sum(d["transitionWorkOrder", "budget_exceeded", "Manager"] for d in requirements(72, attempt).values()) == 1
    assert all(guarded_supply(org, "budget_exceeded", "Manager") == 0 for org in catalog.orgs.values())


def test_trace_retains_drop_and_unobserved_ordinals(tmp_path):
    path = tmp_path / "hold.wbslots"
    header = HEADER.pack(b"WBSLOTS1", 3, 30, 10 * NS, 1234, NS, 56, 1)
    dispatched = RECORD.pack(5, 6, 7, 8, 28, 2, 13, 22, 200, 0, 0, 1, 1, 1, 3)
    dropped = RECORD.pack(333_333_345, *([0] * 13), 1)
    path.write_bytes(header + dispatched + dropped + bytes(RECORD.size))
    trace = Trace(tmp_path, Phase("hold", 30, 1).record())
    a, b, c = trace
    assert trace.anchor == 1234 and trace.max_in_flight == 1
    assert a.correct and a.id == 28 and a.receive == 7
    assert b.due == 333_333_333 and b.outcome == 1 and b.ordinal == 1
    assert c.due == 666_666_666 and c.outcome == 0 and c.ordinal == 2


def test_conflict_requires_one_committed_effect_and_correct_rejection():
    common = {"organisationId": "1", "guard": "stale_version", "status": 200, "actor": {"membershipId": "2"}}
    expected = [
        {**common, "ordinal": index, "conflict": {"pair": 0, "problem": 1, "leg": index},
         "effect": {"kind": "work_order", "id": "31", "action": "updated",
                    "after": {"title": title, "version": 3}, "orderId": "31", "orderVersion": 3}}
        for index, title in enumerate(("First edit", "Second edit"))
    ]
    rows = [
        {"kind": "work_order", "organisationId": "1", "id": "31", "version": 3, "title": "Second edit"},
        {"kind": "activity", "organisationId": "1", "actorId": "2", "action": "updated",
         "recordKind": "work_order", "recordId": "31"},
    ]
    accepted = SimpleNamespace(correct=True, status=200, problem=0, id=31, due=0)
    rejected = SimpleNamespace(correct=True, status=409, problem=1, id=0, due=0)
    recon = Reconciliation(Evidence(rows))
    recon.inspect("hold", 0, expected[0], rejected)
    recon.inspect("hold", 0, expected[1], accepted)
    result = recon.finish()
    assert result["reconciled"] and result["counts"]["reconciledConflicts"] == 1
    recon = Reconciliation(Evidence(rows + rows[1:]))
    recon.inspect("hold", 0, expected[0], accepted)
    recon.inspect("hold", 0, expected[1], rejected)
    result = recon.finish()
    assert not result["reconciled"]
    assert result["errors"]["conflict_pair_mismatch"] == 1
    assert result["errors"]["unexpected_activity"] == 1


def test_block_token_file_and_database_setup(tmp_path):
    path = tmp_path / "block.json"
    write_block(path, ["3", "5", "5"])
    _, bearers = read_block(path, required=["3", "5"])
    assert set(bearers) == {"3", "5"}
    with pytest.raises(FileExistsError):
        write_block(path, ["3"])
    sql = []
    db = SimpleNamespace(execute=sql.append)
    assert install_block(db, path) == 2
    for token in bearers.values():
        assert token not in sql[0]
        assert sha256(token.encode()).hexdigest() in sql[0]
    path.chmod(0o644)
    with pytest.raises(ValueError, match="private"):
        read_block(path)


@pytest.mark.parametrize(
    ("guard", "problem", "kind", "action", "after"),
    [
        ("schedule_overlap", 2, "task", "updated", {"scheduledStart": "2026-01-02T09:00:00.000Z"}),
        ("budget_exceeded", 3, "work_order", "approved", {"state": "approved"}),
    ],
)
def test_distinct_conflict_targets_leave_loser_at_seeded_version(guard, problem, kind, action, after):
    slots = [
        {"organisationId": "1", "ordinal": i, "guard": guard, "status": 200, "body": {"version": 2},
         "conflict": {"pair": 0, "leg": i, "problem": problem}, "actor": {"membershipId": "2"},
         "effect": {"kind": kind, "id": str(31 + i), "action": action, "after": {**after, "version": 3}}}
        for i in range(2)
    ]
    winner = {"kind": kind, "organisationId": "1", "id": "31", "version": 3, **after}
    loser = {"kind": kind, "organisationId": "1", "id": "32", "version": 2}
    activity = {"kind": "activity", "organisationId": "1", "actorId": "2", "action": action,
                "recordKind": kind, "recordId": "31"}
    accepted = SimpleNamespace(correct=True, status=200, problem=0, id=31, due=0)
    rejected = SimpleNamespace(correct=True, status=409, problem=problem, id=0, due=0)
    reconciler = Reconciliation(Evidence([winner, loser, activity]))
    reconciler.inspect("warmup", 0, slots[0], accepted)
    reconciler.inspect("warmup", 0, slots[1], rejected)
    assert reconciler.finish()["reconciled"]

    reconciler = Reconciliation(Evidence([winner, {**loser, "version": 4}, activity]))
    reconciler.inspect("warmup", 0, slots[0], accepted)
    reconciler.inspect("warmup", 0, slots[1], rejected)
    assert reconciler.finish()["errors"]["rejected_target_changed"] == 1
