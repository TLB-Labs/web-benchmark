"""Run one backend in a disposable Docker network. Requires Docker and Python 3."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parent
POSTGRES = "postgres:18@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328"
REDIS = "redis:8-alpine@sha256:5af80107c1eeecb484a2269b80a26d12bfa6521787da4663bd9f19f60a163483"
BACKENDS = {
    "celery": ("celery", ["python", "job.py"]),
    "loco": ("loco", ["probe"]),
    "horizon": ("php", ["php", "horizon.php"]),
    "messenger": ("php", ["php", "messenger.php"]),
    "laravel-rust": ("laravel-rust", ["probe"]),
    "apalis": ("apalis", ["probe"]),
    "river": ("river", ["probe"]),
}
FAILED = {"failed", "failure", "discarded", "aborted", "killed"}


def log(*values):
    print(datetime.now(timezone.utc).isoformat(timespec="milliseconds"), *values, flush=True)


def docker(*args, check=True, data=None):
    result = subprocess.run(
        ["docker", *args], input=data, text=True, capture_output=True, timeout=60,
    )
    if check and result.returncode:
        raise RuntimeError(f"docker {args}: {result.stderr.strip()} {result.stdout.strip()}")
    return result


def until(predicate, seconds):
    deadline = time.monotonic() + seconds
    while True:
        value = predicate()
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(0.35)


class Run:
    def __init__(self, args, image):
        self.args = args
        self.prefix = "queue-recovery-" + args.backend + "-" + uuid.uuid4().hex[:7]
        self.pg = self.prefix + "-pg"
        self.containers = []
        self.workers = []
        _, self.command = BACKENDS[args.backend]
        self.image = image
        self.env = [
            "-e", "DATABASE_URL=postgresql://probe:probe@pg/probe",
            "-e", f"VISIBILITY={args.visibility}",
            "-e", f"REDELIVER_TIMEOUT={args.visibility}",
            "-e", f"KEEPALIVE={args.keepalive}",
            "-e", f"REAPER_AGE={args.reaper_age}",
            "-e", f"REAPER_INTERVAL={args.reaper_interval}",
            "-e", f"EXECUTION_TIMEOUT={args.execution_timeout}",
            "-e", f"HORIZON_TIMEOUT={args.execution_timeout}",
            "-e", f"RIVER_SOFT_STOP={args.river_soft_stop}",
            "-e", f"DURABLE_ATTEMPTS={int(args.durable_attempts)}",
        ]

    def start_container(self, suffix, *opts):
        name = self.prefix + "-" + suffix
        self.containers.append(name)
        docker("run", "-d", "--name", name, "--network", self.prefix, "--cpus", "1", *opts)
        return name

    def setup(self):
        docker("network", "create", self.prefix)
        self.start_container(
            "pg", "--network-alias", "pg", "-e", "POSTGRES_USER=probe",
            "-e", "POSTGRES_PASSWORD=probe", "--tmpfs", "/var/lib/postgresql", POSTGRES,
        )
        if self.args.backend in {"celery", "horizon"}:
            self.start_container(
                "redis", "--network-alias", "redis", "--tmpfs", "/data", REDIS,
                "redis-server", "--save", "", "--appendonly", "no",
            )
        if not until(lambda: docker(
            "exec", self.pg, "pg_isready", "-h", "127.0.0.1", "-U", "probe",
            check=False,
        ).returncode == 0, 20):
            raise RuntimeError("PostgreSQL did not start")
        self.sql((ROOT / "probe.sql").read_text())
        self.control = self.start_container(
            "control", *self.env, "--entrypoint", "sleep", self.image, "infinity",
        )
        log("setup", self.command_run("setup"))

    def sql(self, statement):
        return docker(
            "exec", "-i", self.pg, "psql", "-XAtq", "-v", "ON_ERROR_STOP=1",
            "-U", "probe", "-d", "probe", data=statement,
        ).stdout.strip()

    def command_run(self, *args):
        return docker("exec", self.control, *self.command, *args).stdout.strip()

    def worker(self, label):
        started = time.time()
        name = self.start_container(
            label, "--init", *self.env, "--entrypoint", "setsid", self.image,
            "--wait", "sh", "-c", 'echo $$ >/tmp/worker-group; exec "$@"', "worker",
            *self.command, "work",
        )
        self.workers.append(name)
        if not until(lambda: docker(
            "exec", name, "test", "-s", "/tmp/worker-group", check=False
        ).returncode == 0, 10):
            output = docker("logs", name)
            raise RuntimeError(f"{name} did not start: {output.stdout} {output.stderr}")
        log("worker launched", name)
        return name, started

    def enqueue(self, key, seconds=0, fail=False):
        self.command_run("enqueue", key, str(seconds), str(int(fail)))

    def events(self, key, event=None):
        rows = json.loads(self.sql(
            "select coalesce(json_agg(e order by seq), '[]') from "
            f"(select seq, worker, event, extract(epoch from at) as ts from probe_events where job = '{key}') e"
        ))
        return [row for row in rows if event is None or row["event"] == event]

    def observe(self, key, event, count=1, seconds=18):
        return until(lambda: (rows if len(rows := self.events(key, event)) >= count else []), seconds)

    def signal(self, name, sig, group=False):
        command = 'read group </tmp/worker-group; kill -' + sig + (' -"$group"' if group else ' "$group"')
        when = time.time()
        docker("exec", name, "sh", "-c", command)
        log("signal", sig, "process group" if group else "leader", name)
        return when

    def running(self, name):
        return docker("inspect", "--format", "{{.State.Running}}", name).stdout.strip() == "true"

    def exited(self, name):
        return not self.running(name)

    def stop(self, name):
        if self.running(name):
            self.signal(name, "KILL", group=True)
            if not until(lambda: self.exited(name), 10):
                raise RuntimeError(f"{name} survived group SIGKILL")

    def ready(self, key):
        self.enqueue(key)
        if not (event := self.observe(key, "finish")):
            raise RuntimeError(f"worker did not process readiness probe {key}")
        return event[0]["ts"]

    def report(self, case, passed, **facts):
        log(case, "PASS" if passed else "FAIL", json.dumps(facts, sort_keys=True))

    def healthy(self):
        first, _ = self.worker("healthy-first")
        self.ready("ready-first")
        self.enqueue("healthy", 120)
        if not self.observe("healthy", "start"):
            raise RuntimeError("healthy job never started")
        second, _ = self.worker("healthy-second")
        self.ready("ready-second")
        self.observe("healthy", "finish", seconds=130)
        # A duplicate can finish ahead of the first attempt.
        started = self.events("healthy", "start")
        until(lambda: len(self.events("healthy", "finish")) >= len(started), 125 if len(started) > 1 else 4)
        events = self.events("healthy")
        finishes = self.events("healthy", "finish")
        starts = self.events("healthy", "start")
        duration = finishes[0]["ts"] - starts[0]["ts"] if finishes else None
        self.report("a", len(starts) == len(finishes) == 1 and duration >= 120,
                    duration=duration, status=self.command_run("status", "healthy"), events=events)
        for worker in (first, second):
            self.stop(worker)

    def after_crash(self, key, label):
        worker, launched = self.worker(label)
        ready = self.ready("ready-" + label)
        starts = self.observe(key, "start", 2, self.args.recovery_wait)
        elapsed = starts[1]["ts"] - ready if starts else None
        self.report(key + " recovery", elapsed is not None and elapsed <= 60,
                    seconds_since_ready=elapsed,
                    seconds_since_launch=starts[1]["ts"] - launched if starts else None,
                    ready=ready, events=self.events(key))
        return worker, elapsed is not None and elapsed <= 60

    def crash(self):
        old, _ = self.worker("crash-original")
        self.ready("ready-original")
        self.enqueue("crash", 120)
        assert self.observe("crash", "start")
        time.sleep(self.args.kill_delay)
        self.stop(old)
        worker, recovery = self.after_crash("crash", "crash-replacement")
        finishes = self.observe("crash", "finish", seconds=6)
        events = self.events("crash")
        self.report("b", recovery, events=events)
        self.report("e", bool(finishes)
                    and [row["event"] for row in events].count("effect") == 1
                    and [row["event"] for row in events].count("guarded") >= 1
                    and self.sql("select count(*) from probe_effects where job = 'crash'") == "1"
                    and self.sql("select writes = (select count(*) from probe_effects) from probe_tally") == "t",
                    status=self.command_run("status", "crash"), events=events)
        return worker

    def assert_attempt_budget(self, key, label, expected_errors):
        self.observe(key, "error", expected_errors, 22)
        failed = until(lambda: (
            status if (status := self.command_run("status", key).lower()) in FAILED else ""
        ), 8)
        time.sleep(3)
        events = self.events(key)
        starts = self.events(key, "start")
        delays = [b["ts"] - a["ts"] for a, b in zip(starts, starts[1:])]
        self.report(label, bool(failed) and len(starts) == 3 and all(delay >= 0.9 for delay in delays),
                    status=self.command_run("status", key), delays=delays, events=events)

    def retries(self):
        self.enqueue("errors", fail=True)
        self.assert_attempt_budget("errors", "c errors", expected_errors=3)

    def mixed_retries(self):
        old, _ = self.worker("mixed-original")
        self.ready("ready-mixed-original")
        self.enqueue("mixed", seconds=120, fail=True)
        assert self.observe("mixed", "start")
        time.sleep(self.args.kill_delay)
        self.stop(old)
        self.after_crash("mixed", "mixed-replacement")
        self.assert_attempt_budget("mixed", "c mixed", expected_errors=2)

    def crash_budget(self):
        key = "crash-budget"
        worker, _ = self.worker("budget-original")
        self.ready("ready-budget-original")
        self.enqueue(key, seconds=120, fail=True)
        for attempt in range(1, 4):
            assert self.observe(key, "start", attempt, self.args.recovery_wait)
            time.sleep(self.args.kill_delay)
            self.stop(worker)
            worker, _ = self.worker(f"budget-after-{attempt}")
            self.ready(f"ready-budget-after-{attempt}")
        failed_or_fourth = until(
            lambda: self.command_run("status", key).lower() in FAILED
            or len(self.events(key, "start")) > 3,
            self.args.recovery_wait,
        )
        events = self.events(key)
        self.report("c three kills", bool(failed_or_fourth)
                    and len(self.events(key, "start")) == 3
                    and self.command_run("status", key).lower() in FAILED,
                    status=self.command_run("status", key), events=events)

    def drain(self, worker, graceful):
        label = "graceful" if graceful else "forced"
        active = label + "-active"
        queued = label + "-waiting"
        self.enqueue(active, 8 if graceful else 120)
        assert self.observe(active, "start")
        term = self.signal(worker, "TERM")
        self.enqueue(queued)
        if graceful:
            natural_exit = until(lambda: self.exited(worker), 30)
        else:
            natural_exit = until(lambda: self.exited(worker), max(0, term + 29.05 - time.time()))
        forced = self.running(worker)
        if forced:
            self.stop(worker)
        exit_seconds = time.time() - term
        active_finished = bool(self.events(active, "finish"))
        waiting = self.events(queued, "start")
        if graceful:
            passed = bool(natural_exit) and exit_seconds <= 30 and active_finished and not waiting
            replacement, _ = self.worker("after-graceful")
        else:
            replacement, recovered = self.after_crash(active, "after-forced")
            passed = exit_seconds <= 30 and recovered and not active_finished and not waiting
        self.report("d " + label, passed, seconds_to_exit=exit_seconds, finished=active_finished,
                    forced=forced, waiting_before_replacement=waiting, events=self.events(active))
        return replacement

    def close(self):
        for worker in self.workers:
            output = docker("logs", "--tail", "45", worker, check=False)
            log("worker log", worker, output.stdout + output.stderr)
        for name in reversed(self.containers):
            docker("rm", "-fv", name, check=False)
        docker("network", "rm", self.prefix, check=False)
        remaining = docker("ps", "-a", "--filter", f"name=^{self.prefix}-", "-q").stdout.strip()
        networks = docker("network", "ls", "--filter", f"name=^{self.prefix}$", "-q").stdout.strip()
        if remaining or networks:
            raise RuntimeError(f"cleanup incomplete for {self.prefix}")
        log("cleanup complete", self.prefix)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backend", choices=BACKENDS)
    parser.add_argument("--visibility", type=int, default=135)
    parser.add_argument("--keepalive", type=int, default=5)
    parser.add_argument("--reaper-age", type=int, default=1)
    parser.add_argument("--reaper-interval", type=int, default=1)
    parser.add_argument("--kill-delay", type=float, default=3)
    parser.add_argument("--recovery-wait", type=int, default=150)
    parser.add_argument("--execution-timeout", type=int, default=125)
    parser.add_argument("--river-soft-stop", type=int, default=0)
    parser.add_argument("--durable-attempts", action="store_true")
    parser.add_argument("--only",
                        choices=("all", "healthy", "recovery", "shutdown", "mixed", "crash-budget"),
                        default="all")
    args = parser.parse_args()
    directory, _ = BACKENDS[args.backend]
    with tempfile.TemporaryDirectory() as temp_dir:
        iid = Path(temp_dir) / "image-id"
        subprocess.run(
            ["docker", "build", "--iidfile", str(iid), "-t", "queue-recovery-" + directory,
             str(ROOT / directory)],
            check=True,
        )
        built_image = iid.read_text().strip()
    run = Run(args, built_image)
    log(vars(args), run.prefix, built_image)
    try:
        run.setup()
        if args.only in {"all", "healthy"}:
            run.healthy()
        if args.only in {"all", "recovery"}:
            worker = run.crash()
            if args.only == "all":
                run.retries()
                worker = run.drain(worker, graceful=True)
                run.drain(worker, graceful=False)
        if args.only == "shutdown":
            worker, _ = run.worker("shutdown-original")
            run.ready("ready-shutdown-original")
            worker = run.drain(worker, graceful=True)
            run.drain(worker, graceful=False)
        if args.only == "mixed":
            run.mixed_retries()
        if args.only == "crash-budget":
            run.crash_budget()
    finally:
        run.close()


if __name__ == "__main__":
    main()
