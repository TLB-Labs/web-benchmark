import json
from time import monotonic, sleep

import pytest

from compliance.directory_fixtures import found
from compliance.http import ComplianceFailure, require
from compliance.test_tracer import problem
from wb.runtime.host import docker


class FrankenPhpThreads:
    def __init__(self, web):
        self.web = web

    def read(self, path):
        reply = docker(
            "exec", self.web, "curl", "--fail", "--silent", "--max-time", "2",
            "--unix-socket", "/app/var/run/caddy-admin.sock", f"http://localhost/{path}",
            timeout=3, check=False,
        )
        require(reply.returncode == 0, "Read FrankenPHP diagnostics from the private admin socket")
        return reply.stdout

    def requests(self):
        deadline = monotonic() + 3
        while monotonic() < deadline:
            threads = json.loads(self.read("frankenphp/threads"))["ThreadDebugStates"]
            workers = [thread for thread in threads if thread["Name"].startswith("Worker PHP Thread - ")]
            if workers and all(thread["IsWaiting"] for thread in workers):
                return {thread["Index"]: thread["RequestCount"] for thread in workers}
            sleep(0.05)
        raise ComplianceFailure("Wait for the FrankenPHP workers to finish processing")

    def counters(self):
        metrics = {}
        for line in self.read("metrics").decode().splitlines():
            metric, _, value = line.partition(" ")
            name, _, label = metric.partition("{")
            # Sum per-worker-script series, so any FrankenPHP worker entry is observed.
            if label.startswith('worker="'):
                metrics[name] = metrics.get(name, 0) + float(value)
        require("frankenphp_ready_workers" in metrics, "Observe the FrankenPHP worker group in metrics")
        return {
            "ready": int(metrics["frankenphp_ready_workers"]),
            "restarts": int(metrics.get("frankenphp_worker_restarts", 0)),
            "crashes": int(metrics.get("frankenphp_worker_crashes", 0)),
        }

    def completed_request(self, before):
        after = self.requests()
        require(after.keys() == before.keys(), "The FrankenPHP thread pool stayed fixed")
        changed = [index for index in before if after[index] != before[index]]
        require(len(changed) == 1 and after[changed[0]] == before[changed[0]] + 1,
                "Exactly one worker thread completed the observed request")
        index, = changed
        return index


@pytest.mark.wb_case("organisation.switching", ("getOrganisation", "isolation"))
def test_organisation_switching(api, attempt, control, evidence):
    founders = [found(api, control), found(api, control)]
    expected = []
    for founder, name in zip(founders, ("Switching A", "Switching B"), strict=True):
        settings, _ = api.operation(
            "updateOrganisation", 200, path=founder.path, token=founder.token,
            payload={"name": name, "timeZone": "Europe/London", "version": 1},
        )
        require(settings["name"] == name, "Each organisation has a distinct settings marker")
        expected.append(settings)

    threads = None
    repeats = 1
    if attempt.entry.data["runtime"]["name"] == "FrankenPHP":
        threads = FrankenPhpThreads(attempt.active["web"])
        before = threads.counters()
        repeats = before["ready"]
        require(repeats > 0 and len(threads.requests()) == repeats, "Observe all FrankenPHP workers")

    observations = [set(), set()]
    for order in ((0, 1), (1, 0)):
        # Reverse the order for the second batch so a round-robin pool with an even
        # number of threads also assigns both organisations to the same threads.
        for _ in range(repeats):
            for index in order:
                founder = founders[index]
                counters = threads.requests() if threads else None
                settings, _ = api.operation("getOrganisation", 200, path=founder.path, token=founder.token)
                require(settings == expected[index], "Switch to the addressed organisation's own settings")
                if threads:
                    observations[index].add(threads.completed_request(counters))
        denied, _ = api.operation("getOrganisation", 404, path=founders[1].path, token=founders[0].token)
        problem(denied, "not_found")
        denied, _ = api.operation("getOrganisation", 401, path=founders[0].path)
        problem(denied, "unauthenticated")

    if threads:
        threads.requests()
        after = threads.counters()
        shared = sorted(observations[0] & observations[1])
        evidence["witnesses"]["frankenphpOrganisationSwitching"] = {
            "firstOrganisationThreads": sorted(observations[0]),
            "secondOrganisationThreads": sorted(observations[1]),
            "sharedThreads": shared,
            "before": before,
            "after": after,
        }
        require(before == after, "The FrankenPHP worker group served both organisations without restarting")
        require(shared, "At least one FrankenPHP worker served both organisations")
