"""Campaign snapshot lifetimes and disk projections."""

import os
from shutil import disk_usage, rmtree

from wb.benchmark.schedule import phases
from wb.campaign.protocol import MAX_PROBES, PROBE_SECONDS, replacement_allowed
from wb.campaign.state import fsync_directory, write_record
from wb.runtime.entry import read_json
from wb.runtime.host import InvalidSetup, remove_containers
from wb.runtime.lifecycle import transition_lock
from wb.runtime.services import Services
from wb.runtime.snapshots import POSTGRES_DELTA, campaign_key, prepare_campaign_snapshot

GIB = 1024**3
# Pilot archive sizes were 14.56 GB PostgreSQL and 4.16 GB RustFS. Budget
# overhead for WAL and the filesystem.
POSTGRES_BYTES = 16 * GIB
RUSTFS_BYTES = 5 * GIB
REDIS_BYTES = 8 * 1024**2
DELTA_BYTES = 64 * 1024
ENTRY_BYTES = 32 * 1024**2  # Also covers the dataset manifest and receipt.
CANONICAL_BYTES = POSTGRES_BYTES + RUSTFS_BYTES + ENTRY_BYTES
# Preparation and attempts are serialized. At most one restored volume set is
# live, with extra space for Redis growth, WAL and in-progress evidence.
RESERVE_BYTES = POSTGRES_BYTES + RUSTFS_BYTES + 5 * GIB
# A 500 arrivals/s Enterprise plan compressed to 45 bytes per slot and
# 0.92 MB of uploads. Capture budgets include native traces (64 bytes per
# slot), reconciliation and compressed runtime logs.
PLAN_BYTES_PER_SLOT = 96
CAPTURE_BYTES_PER_SLOT = 192
UPLOAD_BYTES_PER_PLAN = 2 * 1024**2
EVIDENCE_BYTES_PER_ATTEMPT = 4 * 1024**2


def session_name(slot):
    if slot["pass"] == "search":
        return "search"
    kind = "overload" if slot["pass"] == "overload" else "block"
    return f"{kind}-{slot['block']}"


def next_session(state):
    if state.milestone("confirmation") is None:
        return "search"
    for slot, _ in pending_slots(state, ("confirmation", "reference", "overload")):
        return session_name(slot)
    if "baseline" in state.manifest["allocations"] and state.milestone("overload") is None:
        return "overload-1"
    return None


def pending_slots(state, kinds):
    slots = sorted((slot for kind in kinds for slot in state.slots(kind)), key=lambda row: row["id"])
    for slot in slots:
        if slot["skip"]:
            continue
        attempts = state.attempts(slot["id"])
        if not attempts or replacement_allowed([attempt["attribution"] for attempt in attempts]):
            yield slot, 2 - len(attempts)


def evidence_bytes(program, conditions, attempts_per_condition=2):
    slots = sum(phase.count for phase in program)
    plan = slots * PLAN_BYTES_PER_SLOT + UPLOAD_BYTES_PER_PLAN
    capture = slots * CAPTURE_BYTES_PER_SLOT + EVIDENCE_BYTES_PER_ATTEMPT
    return conditions * (plan + attempts_per_condition * capture)


def remaining_evidence(state, name):
    ceiling = state.manifest["calibration"]["ceiling"]
    if name == "search":
        used, = state.db.execute("SELECT COUNT(*) FROM attempts JOIN schedule ON schedule.id = attempts.slot "
                                 "WHERE schedule.pass = 'search'").fetchone()
        budget = MAX_PROBES * len(state.manifest["searchOrder"])
        return evidence_bytes(phases(ceiling, seconds=PROBE_SECONDS), max(0, budget - used), 1)
    if name.startswith("overload"):
        if state.milestone("overload") is None:
            return None  # Rates are still unknown, so use the plan's ceiling estimate.
        kinds = ("overload",)
    else:
        kinds = ("confirmation", "reference")
    return sum(evidence_bytes(phases(slot["rate"], seconds=180 if slot["pass"] == "reference" else 300,
                                     overload=slot["pass"] == "overload", ceiling=ceiling), 1, attempts)
               for slot, attempts in pending_slots(state, kinds) if session_name(slot) == name)


def disk_plan(manifest, keys):
    ceiling = manifest["calibration"]["ceiling"]
    baseline = {key for (entry, allocation), key in keys.items() if allocation == "baseline"}
    all_keys = set(keys.values())
    roster = len(manifest["entries"]) if baseline else 0
    search = evidence_bytes(phases(ceiling, seconds=PROBE_SECONDS), MAX_PROBES * len(keys), 1)
    scored = evidence_bytes(phases(ceiling), 2 * len(keys))
    scored += sum(evidence_bytes(phases(rate, seconds=180), roster)
                  for rate in {100, 500, manifest["referenceHigh"]} if 0 < rate <= ceiling and roster)
    overload = evidence_bytes(phases(ceiling, overload=True, ceiling=ceiling), roster)
    stages = [("search", all_keys, search)]
    stages.extend((f"block-{block['id']}", all_keys, scored) for block in manifest["blocks"])
    if baseline:
        stages.extend((f"overload-{block['id']}", baseline, overload) for block in manifest["blocks"])

    retained = 0
    sessions = []
    for name, snapshots, evidence in stages:
        retained += evidence
        archives = CANONICAL_BYTES + len(snapshots) * ENTRY_BYTES
        sessions.append({"name": name, "snapshots": sorted(snapshots), "archiveBytes": archives,
                         "evidenceBytes": evidence, "retainedEvidenceBytes": retained,
                         "peakBytes": archives + retained + RESERVE_BYTES})
    return {"reserveBytes": RESERVE_BYTES, "sessions": sessions}


def require_space(free, required, session):
    if free < required:
        raise InvalidSetup(f"campaign session {session} needs {required:,} free bytes including the reserve "
                           f"({free:,} available)")


def check_delta_budget(size):
    if size > DELTA_BYTES:
        raise InvalidSetup(f"campaign PostgreSQL delta exceeds its {DELTA_BYTES:,}-byte budget")


def report_disk(plan, directory):
    location = next(path for path in (directory, *directory.parents) if path.is_dir())
    free = disk_usage(location).free
    print(f"Disk projection with {free:,} free bytes and a {plan['reserveBytes']:,}-byte restore reserve:")
    for session in plan["sessions"]:
        print(f"  {session['name']}: peak {session['peakBytes']:,} bytes "
              f"({session['archiveBytes']:,} archives, {session['retainedEvidenceBytes']:,} retained evidence)")
    for session in plan["sessions"]:
        require_space(free, session["peakBytes"], session["name"])


class SnapshotCache:
    def __init__(self, directory, runtime, dataset, bundle, plan):
        self.directory = directory / "snapshots"
        self.pending = self.directory / ".pending"
        self.canonical = self.directory / "canonical"
        self.receipts = directory / "snapshot-receipts"
        self.runtime = runtime
        self.dataset = dataset
        self.bundle = bundle
        self.sessions = {session["name"]: session for session in plan["sessions"]}
        self.reserve = plan["reserveBytes"]
        self.session = None

    def recover(self):
        with transition_lock(wait=60):
            if not self.pending.exists():
                return
            marker = self.pending / "owner.json"
            if marker.is_file():
                owner = read_json(marker)["id"]
                active = read_json(self.runtime.active) if self.runtime.active.exists() else None
                if active and active["id"] == owner:
                    self.runtime.cleanup(active)
                else:
                    remove_containers(owner)
                    Services(owner, self.pending, self.runtime.pins, False, None).remove_volumes()
                rmtree(self.runtime.state / "attempts" / owner, ignore_errors=True)
            rmtree(self.pending)

    def enter(self, name, *, evidence=None):
        if name == self.session and name is not None:
            return self.reserve
        self.directory.mkdir(mode=0o700, exist_ok=True)
        onward = list(self.sessions.values())
        onward = onward[list(self.sessions).index(name):] if name is not None else []
        needed = {key for session in onward for key in session["snapshots"]}
        with transition_lock(wait=60):
            for key in {key for session in self.sessions.values() for key in session["snapshots"]} - needed:
                path = self.directory / key
                if path.exists():
                    rmtree(path)
            if name is None and self.canonical.exists():
                rmtree(self.canonical)
        required = self.reserve
        if name is not None:
            session = self.sessions[name]
            required += session["evidenceBytes"] if evidence is None else evidence
            required += ENTRY_BYTES * sum(not (self.directory / key).is_dir() for key in session["snapshots"])
            if not self.canonical.is_dir():
                required += CANONICAL_BYTES
            require_space(disk_usage(self.directory).free, required, name)
        self.session = name
        return required

    def prepare(self, entry):
        build = entry.built_images()
        key = campaign_key(entry, build, self.dataset)
        if key not in self.sessions[self.session]["snapshots"]:
            raise InvalidSetup("snapshot inputs differ from the sealed session disk plan")
        target = self.directory / key
        if not target.is_dir():
            try:
                with transition_lock(wait=60):
                    if not self.canonical.is_dir():
                        self.create(self.canonical, entry, build)
                    self.create(target, entry, build, canonical=self.canonical)
            except BaseException:
                self.recover()
                raise
        self.runtime.campaign_receipt(entry, build, target, self.dataset)
        return target, self.dataset

    def create(self, target, entry, build, *, canonical=None):
        budget = ENTRY_BYTES if canonical else CANONICAL_BYTES
        require_space(disk_usage(self.directory).free, budget + self.reserve, self.session)
        self.pending.mkdir(mode=0o700)
        owner = os.urandom(12).hex()
        write_record(self.pending / "owner.json", {"id": owner})
        fsync_directory(self.directory)
        prepare_campaign_snapshot(self.runtime, entry, build, self.dataset, self.bundle, self.pending, owner,
                                  canonical=canonical)
        receipt = self.pending / "receipt.json"
        limits = {"redis": REDIS_BYTES} if canonical else {"postgresql": POSTGRES_BYTES, "rustfs": RUSTFS_BYTES}
        for service, size in read_json(receipt)["archiveBytes"].items():
            if size > limits[service]:
                raise InvalidSetup(f"campaign {service} archive exceeds its {limits[service]:,}-byte budget")
        if canonical:
            check_delta_budget((self.pending / POSTGRES_DELTA).stat().st_size)
        if sum(path.stat().st_size for path in self.pending.iterdir()) > budget:
            raise InvalidSetup(f"campaign snapshot exceeds its {budget:,}-byte budget")
        require_space(disk_usage(self.directory).free, self.reserve, self.session)
        for path in self.pending.iterdir():
            with path.open("rb") as stream:
                os.fsync(stream.fileno())
        fsync_directory(self.pending)
        self.receipts.mkdir(mode=0o700, exist_ok=True)
        (self.receipts / f"{owner}.json").hardlink_to(receipt)
        fsync_directory(self.receipts)
        fsync_directory(self.directory.parent)
        self.pending.rename(target)
        fsync_directory(self.directory)
        rmtree(self.runtime.state / "attempts" / owner)
