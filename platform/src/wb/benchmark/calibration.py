"""Measure the instrumented runner against a dedicated loopback fixture."""

from contextlib import contextmanager
import ctypes
from datetime import datetime, UTC
import os
import select
import signal
import subprocess
import time

from wb.benchmark.plan_io import encode, seal, uploads
from wb.benchmark.planner import PROBLEMS, TRANSITIONS
from wb.benchmark.runner import GROUP_ZERO, clean_delivery, pinned, run_attempt
from wb.benchmark.schedule import Phase, rng, schedule
from wb.dataset.model import ATTACHMENT_BANDS
from wb.campaign.environment import fingerprint

# Descending candidates per tier. Confirm the first clean candidate in
# each tier; lower candidates are needed only when a higher one fails.
DEFAULT_RATES = (
    1000, 750, 500, 5000, 4000, 2500, 20_000, 15_000, 10_000,
    100_000, 75_000, 50_000, 30_000,
)


def tier(rate):
    return sum(rate > boundary for boundary in (1000, 5000, 20_000))


PROBLEM_NAMES = {
    "stale_version": "Stale version", "schedule_overlap": "Schedule overlap", "budget_exceeded": "Budget exceeded",
}


def load_observation():
    # %CPU over a fresh top sample, rather than lifetime ps percentages.
    top = subprocess.check_output(["top", "-b", "-n", "2", "-d", "0.5", "-w", "130"], text=True)
    final = top[top.rindex("top -"):]
    rows = []
    for line in final.splitlines():
        fields = line.split()
        if len(fields) >= 12 and fields[0].isdigit():
            rows.append({"pid": int(fields[0]), "cpuPercent": float(fields[8]), "command": fields[11]})
    load = os.getloadavg()
    return {"at": datetime.now(UTC).isoformat(), "load": load, "top": rows[:12],
            "idle": load[0] < 1 and not any(item["cpuPercent"] >= 20 for item in rows)}


def idle_after_staging():
    # Sealing a large plan can leave the one-minute load average elevated
    # after the planner has stopped. Keep the same idle gate and give that
    # history time to decay if the fresh process sample is quiet.
    for _ in range(6):
        observation = load_observation()
        if observation["idle"] or any(item["cpuPercent"] >= 20 for item in observation["top"]):
            return observation
        time.sleep(5)
    return load_observation()


class FastResponses:
    def __init__(self, directory, seed):
        self.directory = directory
        self.assets = uploads(directory / "uploads", seed)
        self.response_ids = {}
        self.responses = []

    def add(self, value):
        key = encode(value)
        if key not in self.response_ids:
            self.response_ids[key] = len(self.responses)
            self.responses.append(value)
        return self.response_ids[key]

    def slots(self, seed, phase):
        random = rng(seed, phase.name, "fixture")
        for slot in schedule(seed, phase):
            yield self.slot(slot, random, phase.name)

    def slot(self, slot, random, phase):
        op = slot.operation
        organisation = {"local": "1", "established": "9", "largest": "10"}[slot.size]
        membership = {"Technician": "3", "Manager": "2", "Viewer": "10", "Administrator": "1"}[slot.role]
        prefix = "/organisations/" + organisation
        identity = "1234"
        path = op.path if op.name == "createSession" else prefix + op.path.format(id=identity)
        spec = {
            "ordinal": slot.ordinal, "operation": op.name, "method": op.method,
            "path": path, "status": op.status, "guard": slot.guard,
            "organisationSize": slot.size, "organisationId": organisation,
            "actor": {"membershipId": membership, "userId": membership, "role": slot.role},
        }
        response = {"status": op.status, "headers": {"Content-Type": "application/json"}, "delayMicros": 0}
        # Require occasional slow full responses and login-scale latency in the fixture.
        if slot.ordinal % 181 == 0:
            response["delayMicros"] = 30_000
        value = {"id": identity, "version": 4, "title": "Inspect the water pressure and check site access"}
        if op.name == "createSession":
            spec["fixtureLoginUserId"] = membership
            value = {
                "accessToken": "A" * 43, "tokenType": "Bearer",
                "expiresAt": "<fixture-expiry>",
            }
            response["hasSession"] = True
            response["delayMicros"] = 110_000
        elif op.name == "downloadAttachment":
            band = random.choices(range(4), (70, 24, 5, 1))[0]
            variant = random.randrange(4)
            key, file = next((name, entry) for name, entry in self.assets.items()
                             if name.startswith(f"uploads/{band}-{variant}-0."))
            response["bodyFile"] = str(self.directory / key)
            response["headers"] = {
                "Content-Type": file["mediaType"],
                "Content-Disposition": "attachment; filename=fixture; filename*=UTF-8''fixture",
            }
            spec["download"] = {"sha256": file["sha256"], "sizeBytes": file["bytes"], "mediaType": file["mediaType"]}
        elif op.name.startswith("list"):
            limit = random.choices((10, 25, 100), (15, 75, 10))[0]
            task_list = op.name == "listTasks"
            total = 4 if task_list else 469
            offset = 0 if task_list or random.randrange(4) else limit
            spec["path"] += f"?offset={offset}&limit={limit}"
            spec["page"] = {"limit": limit, "offset": offset, "seededTotal": total, "exactTotal": total}
            item_sizes = {"listWorkOrders": 425, "listActivityRecords": 480, "listTasks": 410,
                          "listComments": 170, "listNotifications": 400, "listProjects": 135, "listCustomers": 162}
            items = [
                {"id": str(i + 1000), "title": "Fixture", "description": "x" * item_sizes[op.name]}
                for i in range(min(total - offset, limit))
            ]
            value = {"items": items, "limit": limit, "offset": offset, "total": total}
        elif op.name == "getDashboard":
            value = {"asOf": "2026-01-01T12:00:00.000Z", "activeCustomerCount": 50, "activeProjectCount": 85,
                     "workOrderCountsByState": {"draft": 7, "approved": 8, "in_progress": 18, "completed": 7,
                                                "closed": 55, "cancelled": 5},
                     "taskCountsByState": {"to_do": 120, "in_progress": 15, "blocked": 4, "done": 60, "cancelled": 2},
                     "overdueWorkOrderCount": 4}
            spec["checkFields"] = list(value)
        elif op.name == "createAttachment":
            band = random.choices(range(4), (70, 24, 5, 1))[0]
            variant = random.randrange(4)
            kind = random.choices(("project", "work_order", "task"), (15, 60, 25))[0]
            parent = {"type": kind, "id": identity}
            spec["upload"] = {"parent": parent, "band": band, "variant": variant, "marker": f"{phase}-{slot.ordinal}"}
            spec["check"] = {"parent": parent, "sizeBytes": ATTACHMENT_BANDS[band]}
            value.update(spec["check"])
        elif op.name == "createReport":
            spec["body"] = {"projectId": None, "fromDate": "2025-04-01", "toDate": "2025-04-30"}
            spec["headers"] = {"Idempotency-Key": "243a84cf-ce80-4480-8baa-11d9153cc80a"}
            spec["check"] = {**spec["body"], "requesterId": membership, "state": "queued"}
            value.update(spec["check"])
            response["headers"]["Location"] = f"{prefix}/reports/{identity}"
        elif op.name == "markNotificationRead":
            spec["body"] = {"read": True}
        elif op.method in ("PATCH", "POST"):
            spec["body"] = {"title": f"Inspect site {slot.ordinal}"}
            if op.name in ("transitionWorkOrder", "transitionTask"):
                action, state = TRANSITIONS[slot.guard]
                spec["body"] = {"action": action, "version": 3}
                spec["check"] = {"state": state}
                value.update(spec["check"])
            elif op.method == "PATCH":
                spec["body"]["version"] = 3
                spec["check"] = {"version": 4}
        elif op.status == 200:
            spec["check"] = {"id": identity}
            value["description"] = "x" * (1700 if op.name == "getWorkOrder" else 520)
        if slot.pair is not None:
            spec["conflict"] = {"pair": slot.pair, "leg": slot.leg, "problem": PROBLEMS[slot.guard]}
            if slot.leg:
                response["status"] = 409
                response["headers"]["Content-Type"] = "application/problem+json"
                value = {"status": 409, "type": "https://tlb-labs.github.io/web-benchmark/problems/" + slot.guard,
                         "title": PROBLEM_NAMES[slot.guard], "detail": "The request conflicts with current state."}
        if response["status"] != 204 and "bodyFile" not in response:
            response["body"] = encode(value)
        spec["fixtureResponse"] = self.add(response)
        return spec

    def finish(self):
        recipe = self.directory / "responses.json"
        recipe.write_text(encode(self.responses), encoding="utf-8")
        return recipe


@contextmanager
def serve(fixture, fixture_input):
    parent = os.getpid()
    libc = ctypes.CDLL(None, use_errno=True)

    def parent_death_signal():
        # A killed calibration must not leave a fixture behind. Check for
        # parent death between the fork and installation of the signal.
        if libc.prctl(1, signal.SIGTERM, 0, 0, 0) or os.getppid() != parent:
            os._exit(125)

    with subprocess.Popen(
        ["taskset", "-c", GROUP_ZERO, str(fixture), str(fixture_input)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, preexec_fn=parent_death_signal,
    ) as process:
        try:
            ready, _, _ = select.select([process.stdout], [], [], 30)
            address = process.stdout.readline().strip() if ready else ""
            if not address.startswith("127.0.0.1:"):
                raise ValueError("calibration fixture did not announce a loopback listener")
            yield "http://" + address
        finally:
            process.terminate()
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()


def calibrate(root, output, tools, rates, *, seed, seconds, repeat, confirmed, container_prefix=None):
    if confirmed and (seconds != 300 or repeat < 2):
        raise ValueError("confirmation requires at least two 300-second holds")
    fixture, _ = pinned(root, tools, "wb-fixture")
    output = output.absolute()
    output.mkdir(mode=0o700, parents=True)
    result = {"version": 1, "seed": str(seed), "provisional": True, "holds": [],
              "highestTestedCleanRate": None, "ceiling": None}
    clean_rates = []
    if confirmed:
        result["host"] = fingerprint()
        result["k6Sha256"] = pinned(root, tools, "k6-wb")[1]["binarySha256"]
        result["fixtureSha256"] = pinned(root, tools, "wb-fixture")[1]["fixtureSha256"]
        initial = load_observation()
        if not initial["idle"]:
            result["initialHost"] = initial
            result["reason"] = "host_busy"
            (output / "calibration.json").write_text(encode(result), encoding="utf-8")
            return result
    default_rates = rates is None
    rates = DEFAULT_RATES if default_rates else rates
    for rate in rates:
        if default_rates and tier(rate) in {tier(clean) for clean in clean_rates}:
            continue
        all_clean = True
        for index in range(repeat):
            group = output / f"{rate}-{index + 1}"
            group.mkdir()
            hold = Phase("hold", rate, seconds)
            replies = FastResponses(group, seed)
            plan = group / "plan"
            seal(root, plan, seed, None, [hold], lambda phase: replies.slots(seed, phase), kind="calibration")
            # Finish staging before checking for unrelated activity.
            environment = idle_after_staging() if confirmed else load_observation()
            if confirmed and not environment["idle"]:
                result["initialHost"] = environment
                result["reason"] = "host_busy"
                (output / "calibration.json").write_text(encode(result), encoding="utf-8")
                return result
            with serve(fixture, replies.finish()) as url:
                name = f"{container_prefix}-{rate}-{index + 1}" if container_prefix else None
                receipt = run_attempt(root, plan, group / "attempt", tools, url, container_name=name)
            if receipt["exitCode"] in (130, 143, -2, -15):
                result["reason"] = "interrupted"
                (output / "calibration.json").write_text(encode(result), encoding="utf-8")
                raise KeyboardInterrupt
            observed = receipt["phases"][0]
            delivery = receipt["exitCode"] == 0 and clean_delivery(observed)
            all_clean &= delivery
            result["holds"].append({"rate": hold.record()["rate"], "repeat": index + 1, "deliveryClean": delivery,
                                    "initialHost": environment, "attempt": str((group / "attempt").relative_to(output)),
                                    **observed})
            (output / "calibration.json").write_text(encode(result), encoding="utf-8")
        if all_clean:
            clean_rates.append(rate)
    if clean_rates:
        result["highestTestedCleanRate"] = Phase("hold", max(clean_rates), seconds).record()["rate"]
    # A provisional study never produces a campaign ceiling. Every requested
    # tier must have been exercised before confirming one.
    result["cleanRates"] = [Phase("hold", rate, seconds).record()["rate"] for rate in sorted(clean_rates)]
    idle = all(hold["initialHost"]["idle"] for hold in result["holds"])
    if confirmed and idle and {tier(rate) for rate in rates} == {0, 1, 2, 3} and clean_rates and result["host"] == fingerprint():
        result["provisional"] = False
        result["ceiling"] = result["highestTestedCleanRate"]
    (output / "calibration.json").write_text(encode(result), encoding="utf-8")
    return result
