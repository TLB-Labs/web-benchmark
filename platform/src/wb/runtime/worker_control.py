"""Operate an attempt's declared worker containers while its services stay live."""

from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from wb.runtime.entry import read_json
from wb.runtime.host import HOST, InvalidSetup, docker, inspect, stop_containers, wait_for
from wb.runtime.lifecycle import queue_counts, transition_lock

# Wait out another checkout's brief transition, such as a refused start, instead of failing a fault case.
LOCK_WAIT = 120


class WorkerControl:
    def __init__(self, runtime, record, entry):
        self.runtime = runtime
        self.record = record
        self.entry = entry
        self.build = entry.built_images()
        self.services = runtime.service_runtime(
            record, read_json(Path(record["snapshot"]) / "credentials.json"),
        )
        self.names = record["workers"]
        if not self.names or entry.data["queue"] is None:
            raise InvalidSetup("worker control requires declared workers and a queue")

    def check_ownership(self):
        if (
            self.record["phase"] != "running"
            or Path(self.record["root"]) != self.runtime.root
            or read_json(self.runtime.active) != self.record
        ):
            raise InvalidSetup("worker control requires this checkout's active attempt")
        owned = docker(
            "ps", "-a", "--filter", f'label=wb.runtime={self.record["id"]}', "--format", "{{.Names}}",
        ).stdout.decode().splitlines()
        if not set(self.names) <= set(owned):
            raise InvalidSetup("worker control could not verify ownership of every worker")

    def inspect_queue(self, *, timeout=10):
        output = self.runtime.entry_command(
            self.entry, self.build, self.services, "queueInspect",
            slice_name=self.runtime.slice(self.record).name, timeout=timeout,
        )
        return queue_counts(output, self.entry.data["queue"]["names"])

    def stop(self, signal="SIGTERM", *, on_stopping=None, on_signaled=None):
        if signal not in {"SIGTERM", "SIGKILL"}:
            raise ValueError("worker control supports SIGTERM and SIGKILL")
        with transition_lock(wait=LOCK_WAIT):
            self.check_ownership()
            return stop_containers(
                dict.fromkeys(self.names, signal), on_stopping=on_stopping, on_signaled=on_signaled,
            )

    def replace(self, *, proxy_ports=None):
        with transition_lock(wait=LOCK_WAIT):
            self.check_ownership()
            if any(inspect(name)["Running"] for name in self.names):
                raise InvalidSetup("stop the attempt's workers before replacing them")

            bindings = self.services.bindings()
            for binding, port in (proxy_ports or {}).items():
                if binding not in {"WB_DATABASE_URL", "WB_S3_ENDPOINT"} or not 1 <= port <= 65535:
                    raise ValueError("only PostgreSQL and S3 worker loopback ports can be redirected")
                url = urlsplit(bindings[binding])
                if url.hostname != HOST:
                    raise InvalidSetup("worker fault observers require loopback dependencies")
                # Keep authentication, database, and all other service settings intact.
                authority = url.netloc.rsplit(":", 1)[0]
                bindings[binding] = url._replace(netloc=f"{authority}:{port}").geturl()

            docker("rm", *self.names)
            markers = self.runtime.start_workers(self.entry, self.build, bindings, self.record)
            ready_times = {}

            def ready():
                for name, marker in markers.items():
                    state = inspect(name)
                    if not state or not state["Running"]:
                        raise InvalidSetup("a replacement worker exited before readiness")
                    if name not in ready_times and self.runtime.marker_exists(marker):
                        ready_times[name] = monotonic()
                return len(ready_times) == len(markers)

            wait_for("replacement worker ready files", ready)
            return ready_times
