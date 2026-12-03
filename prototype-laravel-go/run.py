#!/usr/bin/env python3
"""Run the disposable Laravel Go probes against the pinned services."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
GO_IMAGE = "golang:1.27.4-trixie@sha256:0265811751813d84b20ece57dc7af6c2f9832595c5e8dc3d138f05aca9f9bf28"
RUSTFS_IMAGE = "rustfs/rustfs:1.0.7@sha256:d56a18b722567850f35bb11f9767d145809e5a98548d4fd3b20fd77318db8774"
FORBIDDEN_PORTS = {18080, 18081, 19000, 5432, 6379, 9000}


def say(event, **fields):
    sys.stdout.write(json.dumps({"event": event, "at": round(time.time(), 3), **fields}) + "\n")
    sys.stdout.flush()


def cmd(*args, env=None, input=None, check=True, timeout=30):
    return subprocess.run(args, text=True, input=input, capture_output=True, env=env, check=check, timeout=timeout)


def until(description, observe, seconds, interval=0.08):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = observe()
        if found:
            return found
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for {description}")


def assert_equal(actual, expected):
    if actual != expected:
        raise AssertionError(f"expected {expected!r}, got {actual!r}")


@contextmanager
def open_process(log, argv, env=None):
    with log.open("w") as output:
        process = subprocess.Popen(argv, env=env, text=True, stdin=subprocess.PIPE,
                                   stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            yield process
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
            process.stdin.close()


def events(log, label, event):
    return [row for line in log.read_text().splitlines() if line.startswith("PROBE ")
            if (row := json.loads(line[6:]))["label"] == label and row["event"] == event]


def witness(log, label, event, seconds=8):
    row = until(f"{log.name} {label} {event}", lambda: events(log, label, event), seconds)[0]
    say("witness", source=log.name, observed=row)
    return row


class Harness:
    def __init__(self, scratch):
        self.scratch = scratch
        self.tag = f"wb87-{uuid.uuid4().hex[:10]}"
        self.pg = self.tag + "-postgres"
        self.rustfs = self.tag + "-rustfs"
        self.pg_password = uuid.uuid4().hex
        self.runtime_password = uuid.uuid4().hex
        self.logs = Path(os.environ.get("WB87_LOGS", HERE / "logs")).resolve()
        self.logs.mkdir(parents=True, exist_ok=True)
        self.binary = str(scratch / "probe")

    def setup(self, stack):
        postgres = tomllib.loads((ROOT / "platform/services.lock.toml").read_text())["postgresql"]
        postgres_image = f"{postgres['image']}@{postgres['digest']}"
        self.container(stack, self.pg, 5432, postgres_image, [
            "--tmpfs", "/var/lib/postgresql", "-e", "POSTGRES_USER=wb_admin", "-e", "POSTGRES_DB=wb",
            "-e", f"POSTGRES_PASSWORD={self.pg_password}",
            "-e", "POSTGRES_INITDB_ARGS=--locale=C.UTF-8 --encoding=UTF8 --auth-host=scram-sha-256"])
        self.container(stack, self.rustfs, 9000, RUSTFS_IMAGE, [
            "-e", "RUSTFS_ACCESS_KEY=prototype", "-e", "RUSTFS_SECRET_KEY=prototype-secret",
            "-e", "RUSTFS_CONSOLE_ENABLE=false"])
        self.pg_port = self.port(self.pg, 5432)
        self.endpoint = f"http://127.0.0.1:{self.port(self.rustfs, 9000)}"
        say("services", postgres=postgres_image, rustfs=RUSTFS_IMAGE)
        until("PostgreSQL ready", lambda: cmd("docker", "exec", self.pg, "pg_isready", "-h", "127.0.0.1", "-U", "wb_admin", check=False).returncode == 0, 30)
        self.wb("apply")
        self.sql(f"ALTER ROLE wb_runtime LOGIN PASSWORD '{self.runtime_password}'")
        print(self.call("migrate", "--force", admin=True), end="", flush=True)
        say("postgres", version=self.sql("SHOW server_version"), migrations=self.sql("TABLE migrations"))
        self.drift("before")
        self.sql((HERE / "seed.sql").read_text())
        until("RustFS ready", lambda: cmd("curl", "-fsS", "--max-time", "2", self.endpoint + "/health", check=False).returncode == 0, 25)
        self.call("storage", "init")
        self.call("storage", "seed")
        self.call("storage", "present")

    def container(self, stack, name, port, image, args):
        stack.callback(cmd, "docker", "rm", "-fv", name, check=False)
        cmd("docker", "run", "-d", "--name", name, "--platform", "linux/amd64", "--cpus", "1",
            "-p", f"127.0.0.1::{port}", *args, image, timeout=120)

    def port(self, name, port):
        bound = int(cmd("docker", "port", name, f"{port}/tcp").stdout.strip().rsplit(":", 1)[1])
        if bound in FORBIDDEN_PORTS:
            raise ValueError(f"Docker chose a reserved port {bound}")
        return bound

    def env(self, name, atomic=True, admin=False):
        role, password = ("wb_admin", self.pg_password) if admin else ("wb_runtime", self.runtime_password)
        env = dict(os.environ, DATABASE_URL=f"postgres://{role}:{password}@127.0.0.1:{self.pg_port}/wb?sslmode=disable&application_name={name}",
                   S3_ENDPOINT=self.endpoint, ATOMIC_FAILER=str(int(atomic)), GOMAXPROCS="2",
                   AWS_CONFIG_FILE="/dev/null", AWS_SHARED_CREDENTIALS_FILE="/dev/null")
        env.pop("AWS_REQUEST_CHECKSUM_CALCULATION", None)
        env.pop("AWS_RESPONSE_CHECKSUM_VALIDATION", None)
        return env

    def call(self, *args, atomic=True, admin=False):
        command = cmd(self.binary, *args, env=self.env("wb87-command", atomic, admin), check=False)
        if command.returncode:
            raise RuntimeError(f"{args}: {command.stdout}{command.stderr}")
        return command.stdout

    def sql(self, sql):
        return cmd("docker", "exec", "-i", self.pg, "psql", "-XqAt", "-U", "wb_admin", "-d", "wb",
                   "-v", "ON_ERROR_STOP=1", input=sql.rstrip(";\n") + ";\n").stdout.strip()

    def wb(self, action, *args):
        result = cmd("uv", "run", "--locked", "--project", str(ROOT / "platform"), "wb", "schema", action,
                     "--container", self.pg, "--database", "wb", "--user", "wb_admin",
                     "--runtime-role", "wb_runtime", *map(str, args), check=False, timeout=120)
        if result.returncode:
            raise RuntimeError(result.stdout + result.stderr)
        print(result.stdout, end="", flush=True)

    def drift(self, phase):
        staging = self.scratch / "drift"
        staging.mkdir(exist_ok=True)
        if not (staging / "schema").exists():
            (staging / "schema").symlink_to(ROOT / "schema", target_is_directory=True)
            (staging / "platform").symlink_to(ROOT / "platform", target_is_directory=True)
        manifest = Path("implementations/fixture/entries/http/entry.yaml")
        target = staging / manifest
        target.parent.mkdir(parents=True, exist_ok=True)
        template = (ROOT / "platform/tests/fixtures/valid-entry.yaml").read_text()
        target.write_text(re.sub(r"(?ms)^  excludedTables:.*?(?=^businessClock:)",
            """  excludedTables:
    public.migrations: migration
    public.jobs: queue
    public.failed_jobs: queue
    public.job_batches: queue
    public.job_batch_jobs: queue
  excludedSequences: [public.migrations_id_seq, public.jobs_id_seq, public.failed_jobs_id_seq]
  rowLevelSecurity: []
""", template))
        self.wb("check", "--root", staging, "--entry", manifest)
        say("zero_drift", phase=phase)

    def dispatch(self, queue, kind, label, *, report=0, delay="0s", pause=False, atomic=True):
        extra = ["pause"] if pause else []
        identifier = self.call("dispatch", queue, kind, str(report), label, delay, *extra, atomic=atomic).strip()
        assert uuid.UUID(identifier)
        return identifier

    @contextmanager
    def worker(self, name, queue, atomic=True):
        log = self.logs / f"{name}.log"
        argv = [self.binary, "queue:work", "--concurrency=1", "--sleep=1", f"--queue={queue}", "database"]
        with open_process(log, argv, self.env(name, atomic)) as process:
            say("worker_process", name=name, pgid=process.pid, queue=queue, atomic=atomic)
            yield process, log

    def ready(self, queue, log, atomic=True):
        name = log.stem + "-ready"
        self.dispatch(queue, "sentinel", name, atomic=atomic)
        return witness(log, name, "after_effect")["at"]

    def kill(self, process, marker):
        sent_at = time.time()
        os.killpg(process.pid, signal.SIGKILL)
        assert_equal(process.wait(timeout=3), -signal.SIGKILL)
        say("group_kill", name=marker, pgid=process.pid)
        return sent_at

    def snapshot(self, job, report):
        return self.sql(f"""
            SELECT (SELECT count(*) FROM jobs WHERE payload::jsonb->>'id' = '{job}') ||
              '|' || (SELECT count(*) FROM failed_jobs WHERE job_id = '{job}') ||
              '|' || state || '|' || attempt_number ||
              '|' || (SELECT count(*) FROM notifications WHERE report_id = {report})
            FROM reports WHERE id = {report}
        """)

    def await_snapshot(self, job, report, expected, seconds=8):
        until(f"queue|failure|report state|attempt|terminal notifications = {expected}",
              lambda: self.snapshot(job, report) == expected, seconds)
        say("queue_failure_report_attempt_notification", report=report, snapshot=expected)

    @contextmanager
    def lock_failures(self, name):
        log = self.logs / f"{name}-locker.log"
        argv = ["docker", "exec", "-i", self.pg, "psql", "-XqAt", "-U", "wb_admin", "-d", "wb", "-v", "ON_ERROR_STOP=1"]
        with open_process(log, argv) as process:
            process.stdin.write("BEGIN; LOCK TABLE failed_jobs IN SHARE MODE; SELECT pg_backend_pid();\n")
            process.stdin.flush()
            try:
                pid = int(until("failure table locker", lambda: log.read_text().strip(), 5))
                yield pid
            finally:
                process.stdin.write("ROLLBACK;\n\\q\n")
                process.stdin.flush()
                assert_equal(process.wait(timeout=5), 0)

    def witness_lock(self, name, statement, blocker=None, seconds=6):
        blocker_check = f"AND {blocker} = ANY(pg_blocking_pids(pid))" if blocker else ""
        query = f"""
            SELECT pid || '|' || wait_event_type || '|' || wait_event ||
                   '|' || array_to_string(pg_blocking_pids(pid), ',') || '|' || query
            FROM pg_stat_activity
            WHERE application_name = '{name}' AND wait_event_type = 'Lock'
              AND cardinality(pg_blocking_pids(pid)) > 0 AND query ILIKE '{statement}%' {blocker_check}
        """
        waiting = until(f"blocked {name} statement", lambda: self.sql(query), seconds, interval=0.35)
        say("postgres_blocked", name=name, observed=waiting)

    def schema(self):
        print(self.call("schema", "model"), end="", flush=True)
        log1, log2 = self.logs / "counter-holder.log", self.logs / "counter-waiter.log"
        with open_process(log1, [self.binary, "schema", "holder"], self.env("counter-holder")) as holder:
            assert_equal(witness(log1, "holder", "acquired_lock")["read"], 0)
            with open_process(log2, [self.binary, "schema", "waiter"], self.env("counter-waiter")) as waiter:
                witness(log2, "waiter", "request_lock")
                self.witness_lock("counter-waiter", "select", int(self.sql(
                    "SELECT pid FROM pg_stat_activity WHERE application_name='counter-holder' AND state='idle in transaction'")))
                assert_equal(self.sql("SELECT last_number FROM work_order_counters WHERE organisation_id=10"), "0")
                holder.stdin.write("x")
                holder.stdin.flush()
                assert_equal(holder.wait(timeout=5), 0)
                assert_equal(witness(log2, "waiter", "acquired_lock")["read"], 1)
                assert_equal(waiter.wait(timeout=5), 0)
        assert_equal(self.sql("SELECT last_number FROM work_order_counters WHERE organisation_id=10"), "2")
        say("counter_commits", inputs=[0, 1], final=2)

    def storage(self):
        for mode in ("native", "sdk"):
            log = self.logs / f"storage-{mode}.log"
            with open_process(log, [self.binary, "storage", mode], self.env("storage-" + mode)) as process:
                assert_equal(process.wait(timeout=35), 0)
            say("storage_pass", mode=mode)

    def healthy(self):
        queue, label = "healthy", "near-120"
        with self.worker("healthy-owner", queue) as (_, owner), self.worker("healthy-competitor", queue) as (_, competitor):
            job = self.dispatch(queue, "report", label, report=1, delay="118s")
            log = until("healthy start on one worker", lambda: next((log for log in (owner, competitor)
                        if events(log, label, "start")), None), 8)
            other = competitor if log == owner else owner
            started = witness(log, label, "start")["at"]
            self.ready(queue, other)
            original = self.sql(f"SELECT reserved_at FROM jobs WHERE payload::jsonb->>'id'='{job}'")
            time.sleep(63)
            lease = self.sql(f"SELECT attempts || '|' || reserved_at FROM jobs WHERE payload::jsonb->>'id'='{job}'")
            assert lease.startswith("1|") and lease != f"1|{original}"
            assert_equal(events(other, label, "start"), [])
            say("healthy_heartbeat", original=original, current=lease)
            finish = witness(log, label, "after_effect", 62)
            elapsed = finish["at"] - started
            assert 117.5 <= elapsed < 120 and finish["changed"]
            self.await_snapshot(job, 1, "0|0|ready|1|1")
            say("healthy_report", duration_seconds=round(elapsed, 3))

    def early(self):
        queue = "early"
        with self.worker("early-original", queue) as (worker, log):
            job = self.dispatch(queue, "report", queue, report=2, delay="2s")
            witness(log, queue, "claimed")
            self.kill(worker, queue)
        self.await_snapshot(job, 2, "1|0|running|1|0")
        with self.worker("early-replacement", queue) as (_, log):
            ready = self.ready(queue, log)
            started = witness(log, queue, "start", 180)
            assert_equal(started["attempt"], 2)
            self.await_snapshot(job, 2, "0|0|ready|2|1")
            assert 0 <= started["at"] - ready <= 180
            say("early_recovery", from_readiness_seconds=round(started["at"] - ready, 3))

    def shutdown(self):
        queue = "shutdown"
        with self.worker("shutdown-original", queue) as (worker, log):
            job = self.dispatch(queue, "report", queue, report=3, delay="35s")
            witness(log, queue, "claimed")
            sentinel = self.dispatch(queue, "sentinel", "queued-sentinel")
            start = time.monotonic()
            worker.send_signal(signal.SIGTERM)
            say("sigterm", pgid=worker.pid, sentinel=sentinel)
            time.sleep(max(0, start + 29.8 - time.monotonic()))
            assert worker.poll() is None
            self.kill(worker, queue)
            elapsed = time.monotonic() - start
            assert 29.7 <= elapsed <= 30
            assert_equal(events(log, "queued-sentinel", "start"), [])
            assert_equal(self.sql(f"SELECT attempts || '|' || (reserved_at IS NULL) FROM jobs WHERE payload::jsonb->>'id'='{sentinel}'"), "0|true")
            say("intake_stopped", sentinel_attempts=0, group_exit_seconds=round(elapsed, 3))
        with self.worker("shutdown-replacement", queue) as (_, log):
            ready = witness(log, "queued-sentinel", "after_effect")["at"]
            started = witness(log, queue, "start", 180)
            assert_equal(started["attempt"], 2)
            self.await_snapshot(job, 3, "0|0|ready|2|1", 45)
            assert 0 <= started["at"] - ready <= 180
            say("shutdown_recovery", from_readiness_seconds=round(started["at"] - ready, 3))

    def graceful_stop(self):
        queue = "graceful-stop"
        with self.worker(queue, queue) as (worker, log):
            job = self.dispatch(queue, "report", queue, report=7, delay="2s")
            witness(log, queue, "claimed")
            sentinel = self.dispatch(queue, "sentinel", "graceful-sentinel")
            worker.send_signal(signal.SIGTERM)
            assert_equal(worker.wait(timeout=8), 0)
            assert_equal(events(log, "graceful-sentinel", "start"), [])
            assert_equal(self.sql(f"SELECT attempts FROM jobs WHERE payload::jsonb->>'id'='{sentinel}'"), "0")
            self.await_snapshot(job, 7, "0|0|ready|1|1")
            say("graceful_intake_stopped_after_slot_freed", sentinel_attempts=0)

    def timeout(self):
        queue = "report-timeout"
        with self.worker(queue, queue) as (worker, log):
            job = self.dispatch(queue, "report", queue, report=8, delay="122s")
            started = witness(log, queue, "start")["at"]
            timed_out = witness(log, queue, "timeout", 126)["at"]
            until("timeout release", lambda: self.sql(f"""
                SELECT reserved_at IS NULL AND available_at > (clock_timestamp() AT TIME ZONE 'UTC')
                FROM jobs WHERE payload::jsonb->>'id'='{job}' AND attempts=1""") == "t", 3)
            self.kill(worker, queue)
            self.await_snapshot(job, 8, "1|0|running|1|0")
            assert_equal(events(log, queue, "after_effect"), [])
            assert 119.9 <= timed_out - started <= 120.2
            say("report_deadline", elapsed_seconds=round(timed_out - started, 3), publications=0)

    def stock_loss(self):
        queue = "stock-loss"
        name = "stock-terminal-boundary"
        with self.lock_failures(name) as blocker, self.worker(name, queue, atomic=False) as (worker, log):
            job = self.dispatch(queue, "error", queue, report=4, atomic=False)
            self.witness_lock(name, "delete from%failed_jobs", blocker, seconds=16)
            starts = events(log, queue, "start")
            assert_equal([row["attempt"] for row in starts], [1, 2, 3])
            gaps = [next_row["at"] - row["at"] for row, next_row in zip(starts, starts[1:])]
            assert all(1.99 <= gap <= 4 for gap in gaps)
            say("ordinary_retry_backoff", seconds=[round(gap, 3) for gap in gaps])
            self.await_snapshot(job, 4, "0|0|queued|0|0")
            self.kill(worker, name)
        with self.worker("stock-replacement", queue, atomic=False) as (_, log):
            self.ready(queue, log, atomic=False)
            self.await_snapshot(job, 4, "0|0|queued|0|0")
        say("stock_terminal_failure_lost", job=job)

    def three_kills(self):
        queue = "three-kills"
        job = self.dispatch(queue, "report", queue, report=5, delay="119s")
        for attempt in (1, 2, 3):
            name = f"hard-kill-{attempt}"
            with self.worker(name, queue) as (worker, log):
                if attempt > 1:
                    self.ready(queue, log)
                assert_equal(witness(log, queue, "claimed", 180)["attempt"], attempt)
                self.kill(worker, name)
            self.await_snapshot(job, 5, f"1|0|running|{attempt}|0")
        # Fourth reservation is for settlement only, never for a handler run.
        name = "atomic-terminal-boundary"
        with self.lock_failures(name) as blocker, self.worker(name, queue) as (worker, log):
            self.ready(queue, log)
            self.witness_lock(name, "insert into failed_jobs", blocker, seconds=180)
            assert_equal(events(log, queue, "start"), [])
            self.await_snapshot(job, 5, "1|0|running|3|0")
            self.kill(worker, name)
        self.await_snapshot(job, 5, "1|0|running|3|0")
        with self.worker("atomic-terminal-replacement", queue) as (_, log):
            ready = self.ready(queue, log)
            finish = witness(log, queue, "atomic_failure_committed", 180)
            assert_equal(finish["attempt"], 5)
            assert 0 <= finish["at"] - ready <= 180
            self.await_snapshot(job, 5, "0|1|failed|3|1")
            assert_equal(events(log, queue, "start"), [])
            say("terminal_failure_recovered", from_readiness_seconds=round(finish["at"] - ready, 3),
                handler_starts=3, failure=self.sql(f"SELECT error FROM failed_jobs WHERE job_id='{job}'"))

    def after_effect(self, kind, report=0):
        queue = f"ack-{kind}"
        label = "delete-object" if kind == "delete" else queue
        with self.worker(queue + "-original", queue) as (worker, log):
            job = self.dispatch(queue, kind, label, report=report, pause=True)
            result = witness(log, label, "after_effect")
            assert result["changed"]
            assert_equal(self.sql(f"SELECT attempts FROM jobs WHERE payload::jsonb->>'id'='{job}'"), "1")
            if kind == "report":
                self.await_snapshot(job, report, "1|0|ready|1|1")
            elif kind == "notifications":
                assert_equal(self.sql(f"SELECT count(*) FROM notifications WHERE command_id='{job}'"), "2")
            else:
                self.call("storage", "missing")
            say("effect_committed_reservation_live", kind=kind, reservation_attempt=1)
            self.kill(worker, queue)
        with self.worker(queue + "-replacement", queue) as (_, log):
            ready = self.ready(queue, log)
            result = witness(log, label, "after_effect", 180)
            assert_equal(result["attempt"], 2)
            assert_equal(result["changed"], kind == "delete")
            assert 0 <= result["at"] - ready <= 180
            until("success acknowledgement", lambda: self.sql(
                f"SELECT count(*) FROM jobs WHERE payload::jsonb->>'id'='{job}'") == "0", 8)
        if kind == "report":
            self.await_snapshot(job, report, "0|0|ready|1|1")
        elif kind == "notifications":
            assert_equal(self.sql(f"""
                SELECT count(DISTINCT n.id) || '|' || count(*) || '|' ||
                    string_agg(e.position::text, ',' ORDER BY n.recipient_membership_id, e.position)
                FROM notifications n JOIN notification_events e ON e.notification_id=n.id
                WHERE n.command_id='{job}'"""), "2|4|1,2,1,2")
        else:
            self.call("storage", "missing")
        say("effect_replayed", kind=kind, from_readiness_seconds=round(result["at"] - ready, 3))


def build(harness):
    if binary := os.environ.get("WB87_BINARY"):
        shutil.copy2(binary, harness.binary)
        return
    repo = str(HERE)
    scratch = str(harness.scratch)
    out = cmd("docker", "run", "--rm", "--name", f"{harness.tag}-go-build", "--platform", "linux/amd64",
              "--cpus", "2", "--user", f"{os.getuid()}:{os.getgid()}", "-e", "GOMAXPROCS=2",
              "-e", "GOCACHE=/out/build", "-e", "GOMODCACHE=/out/mod",
              "-v", f"{repo}:/src:ro", "-v", f"{scratch}:/out", "-w", "/src", GO_IMAGE,
              "bash", "-euc", "go mod verify; go build -mod=readonly -p 2 -o /out/probe .; go version -m /out/probe",
              check=False, timeout=500)
    if out.returncode:
        raise RuntimeError(out.stdout + out.stderr)
    print(out.stdout, end="", flush=True)


def main():
    with tempfile.TemporaryDirectory(prefix="wb87-") as scratch, ExitStack() as stack:
        harness = Harness(Path(scratch))
        build(harness)
        harness.setup(stack)
        cases = {
            "schema": harness.schema, "storage": harness.storage, "healthy": harness.healthy,
            "early": harness.early, "shutdown": harness.shutdown, "graceful": harness.graceful_stop,
            "timeout": harness.timeout, "stock": harness.stock_loss,
            "three-kills": harness.three_kills,
            "ack-report": lambda: harness.after_effect("report", 6),
            "ack-notifications": lambda: harness.after_effect("notifications"),
            "ack-delete": lambda: harness.after_effect("delete"),
        }
        selected = sys.argv[1:] or list(cases)
        with ThreadPoolExecutor(max_workers=len(selected)) as pool:
            results = {pool.submit(cases[name]): name for name in selected}
            failures = []
            for result in as_completed(results):
                name = results[result]
                try:
                    result.result()
                    say("pass", case=name)
                except Exception as error:
                    say("failure", case=name, error=repr(error))
                    failures.append(name)
        harness.drift("after")
        if failures:
            raise SystemExit(f"Failed cases: {', '.join(failures)}")
        say("complete", cases=selected)


if __name__ == "__main__":
    main()
