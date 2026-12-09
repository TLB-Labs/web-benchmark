import json
from hashlib import sha256
import os
import subprocess
import tarfile
import threading
import tomllib
from uuid import uuid4
from pathlib import Path
from types import SimpleNamespace

import pytest

from wb.runtime import cgroups, host, services, slice_helper
from wb.runtime.host import InvalidSetup
from wb.runtime.slice_helper import GIB
from wb.runtime.lifecycle import queue_empty, transition_lock


def test_provision_stages_and_verifies_the_pinned_k6_runtime_image(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    image = tomllib.loads((root / "platform/k6/lock.toml").read_text())["goImage"]
    calls = []
    inspect = ("image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image)
    pull = ("pull", "--platform=linux/amd64", image)

    def docker(*args, **kwargs):
        calls.append(args)
        if args == inspect:
            return SimpleNamespace(returncode=0 if pull in calls else 1, stdout=b"linux/amd64\n")
        assert args == pull

    monkeypatch.setattr(services, "docker", docker)
    monkeypatch.setattr(services, "check_host", lambda: None)
    monkeypatch.setattr(services, "require_whole_cores", lambda _: None)
    monkeypatch.setattr(services, "stage_k6", lambda *_: tmp_path / "bin/k6")

    services.provision(root, tmp_path, {}, "test", check_slice=False)

    assert calls == [inspect, pull, inspect]


def test_restore_hashes_the_extractor_stream_including_trailing_bytes(tmp_path, monkeypatch):
    path = tmp_path / "postgresql.tar"
    payload = tmp_path / "payload"
    payload.write_bytes(b"archive" * 500_000)
    with tarfile.open(path, "w") as archive:
        archive.add(payload, arcname="payload")
    destination = tmp_path / "data"
    destination.mkdir()
    runtime = services.Services("fixture", tmp_path, {}, False, None)
    monkeypatch.setattr(runtime, "image", lambda _: "nginx")

    def extract(*args, timeout):
        assert f"type=bind,source={path},target=/wb-archive.tar,readonly" in args
        script = args[-1].replace("/wb-archive.tar", str(path)).replace("/data ", f"{destination} ")
        script = script.replace("sync -f /data", "true")
        return subprocess.run(["bash", *args[-4:-1], script], check=True, capture_output=True,
                              env=os.environ | {"TMPDIR": str(tmp_path)})

    monkeypatch.setattr(services, "docker", extract)
    checksum = sha256(path.read_bytes()).hexdigest()
    runtime.restore_archive("postgresql", path, checksum)
    assert (destination / "payload").read_bytes() == payload.read_bytes()
    with path.open("ab") as archive:
        archive.write(b"trailing")
    with pytest.raises(InvalidSetup, match="snapshot checksum mismatch for postgresql"):
        runtime.restore_archive("postgresql", path, checksum)


def test_redis_config_mount_is_readable_with_a_private_umask(tmp_path, monkeypatch):
    directory = tmp_path / "attempt"
    directory.mkdir(mode=0o700)
    runtime = services.Services("fixture", directory, {}, True, {"redis": "fixture-password"},
                                ci_without_slice=True)
    monkeypatch.setattr(runtime, "image", lambda _: "redis")

    def start_container(*args, **kwargs):
        config = directory / "redis.conf"
        assert config.stat().st_mode & 0o004
        assert str(config) in " ".join(kwargs["options"])
        assert directory.stat().st_mode & 0o077 == 0

    monkeypatch.setattr(services, "start_container", start_container)
    original_umask = os.umask(0o077)
    try:
        runtime.start_service("redis")
    finally:
        os.umask(original_umask)


def write_cgroup(path, cpus="0-1,12-13", memory="max", swap="max", quota="max 100000"):
    path.mkdir(parents=True, exist_ok=True)
    for name, value in {
        "cpuset.cpus.effective": cpus, "memory.max": memory, "memory.swap.max": swap, "cpu.max": quota,
    }.items():
        (path / name).write_text(value + "\n")


@pytest.fixture
def attempt_tree(tmp_path):
    root = tmp_path / "cgroup"
    slice_name = "wbabc.slice"
    path = Path(slice_name, "docker-test.scope")
    memory = 4 * GIB
    write_cgroup(root, cpus="0-23")
    write_cgroup(root / slice_name, memory=str(memory), swap="0")
    write_cgroup(root / path)
    return root, slice_name, path, memory


def test_effective_limits_from_each_container_pid(monkeypatch, attempt_tree, tmp_path):
    root, slice_name, path, memory = attempt_tree
    proc = tmp_path / "proc"
    (proc / "17").mkdir(parents=True)
    (proc / "17" / "cgroup").write_text(f"0::/{path}\n")
    monkeypatch.setattr(cgroups, "CGROUP", root)
    monkeypatch.setattr(cgroups, "inspect", lambda _: {"Running": True, "Pid": 17})
    pid_cgroup = cgroups.pid_cgroup
    monkeypatch.setattr(cgroups, "pid_cgroup", lambda pid: pid_cgroup(pid, proc))
    evidence = cgroups.AttemptSlice(slice_name, "core-scaling").verify(["web", "worker", "nginx"])
    assert set(evidence) == {"web", "worker", "nginx"}
    assert evidence["web"]["limits"][f"/{slice_name}"]["memory.max"] == str(memory)
    assert evidence["nginx"]["pid"] == 17


@pytest.mark.parametrize(
    "level,file,value,label",
    [
        ("leaf", "cpuset.cpus.effective", "0-23", "effective CPU set"),
        ("leaf", "cpu.max", "100000 100000", "CPU quota"),
        ("slice", "cpu.max", "100000 100000", "CPU quota"),
        ("root", "cpu.max", "100000 100000", "CPU quota"),
        ("slice", "memory.max", "max", "aggregate memory"),
        ("slice", "memory.swap.max", "max", "aggregate memory or swap"),
        ("leaf", "memory.max", "100", "per-container"),
        ("root", "memory.max", "100", "inherited memory"),
    ],
)
def test_reject_resource_mismatch(attempt_tree, level, file, value, label):
    root, slice_name, path, memory = attempt_tree
    directory = {"leaf": root / path, "slice": root / slice_name, "root": root}[level]
    (directory / file).write_text(value)
    with pytest.raises(InvalidSetup, match=label):
        cgroups.verify_limits(root, path, slice_name, cgroups.cpu_set("0-1,12-13"), memory)


def test_reject_container_outside_attempt_slice(attempt_tree):
    root, slice_name, _, memory = attempt_tree
    with pytest.raises(InvalidSetup, match="outside"):
        cgroups.verify_limits(root, Path("system.slice/docker-test.scope"), slice_name, {0, 12}, memory)


def test_cpu_selection_requires_online_smt_siblings(tmp_path):
    (tmp_path / "online").write_text("0-1,12-13")
    for cpu in (0, 1, 12, 13):
        path = tmp_path / f"cpu{cpu}/topology/thread_siblings_list"
        path.parent.mkdir(parents=True)
        path.write_text("0,12" if cpu in (0, 12) else "1,13")
    cgroups.require_whole_cores("0-1,12-13", tmp_path)
    with pytest.raises(InvalidSetup, match="omit an SMT sibling"):
        cgroups.require_whole_cores("0-1", tmp_path)
    with pytest.raises(InvalidSetup, match="unavailable"):
        cgroups.require_whole_cores("0-23", tmp_path)


UNIT = "wb" + "a" * 24 + ".slice"


def test_attempt_uses_policy_helper_without_sudo(monkeypatch):
    calls = []

    def run(*argv, **_):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=b"active\n")

    monkeypatch.setattr(cgroups, "run", run)
    monkeypatch.setattr(cgroups, "require_whole_cores", lambda _: None)
    monkeypatch.setattr(cgroups, "check_host_policy", lambda: None)
    unit = cgroups.AttemptSlice(UNIT, "core-scaling")
    unit.start()
    unit.stop()
    prefix = ("/usr/bin/pkexec", "--disable-internal-agent", cgroups.HELPER)
    assert calls[0] == (*prefix, "start", UNIT, "core-scaling")
    assert calls[-1] == (*prefix, "stop", UNIT)


def test_privileged_helper_starts_only_a_fixed_transient_slice():
    calls = []
    slice_helper.operate(["start", UNIT, "core-scaling"], lambda *argv: calls.append(argv))
    assert calls == [
        (
            "/usr/bin/busctl", "--system", "--allow-interactive-authorization=no", "call",
            "org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager",
            "StartTransientUnit", "ssa(sv)a(sa(sv))", UNIT, "fail", "4",
            "AllowedCPUs", "ay", "2", "3", "48", "MemoryMax", "t", "4294967296",
            "MemorySwapMax", "t", "0", "CPUQuotaPerSecUSec", "t", "18446744073709551615", "0",
        )
    ]


@pytest.mark.parametrize("argv", [
    ["start", "system.slice", "baseline"],
    ["start", UNIT.replace(".slice", ".service"), "baseline"],
    ["start", "wbabc.slice", "baseline"],
    ["start", "wb-" + "a" * 24 + ".slice", "baseline"],
    ["start", UNIT, "0-23"],
    ["start", UNIT, "baseline", "additional-property"],
    ["stop", UNIT, "another.slice"],
    ["restart", UNIT],
])
def test_privileged_helper_rejects_unrelated_units_and_operations(argv):
    with pytest.raises(ValueError):
        slice_helper.operate(argv, lambda *_: pytest.fail("systemd was called for invalid input"))


@pytest.mark.parametrize("unit_id,transient", [(UNIT, "no"), ("system.slice", "yes")])
def test_privileged_helper_will_not_stop_static_or_aliased_units(unit_id, transient):
    def run(*argv):
        assert "show" in argv
        return f"Id={unit_id}\nTransient={transient}\nActiveState=active\n"

    with pytest.raises(ValueError, match="refusing to stop"):
        slice_helper.operate(["stop", UNIT], run)


def test_privileged_helper_stops_the_matching_transient_unit():
    calls = []

    def run(*argv):
        calls.append(argv)
        return f"Id={UNIT}\nTransient=yes\nActiveState=active\n"

    slice_helper.operate(["stop", UNIT], run)
    assert calls[-1] == ("/usr/bin/systemctl", "--system", "--no-ask-password", "stop", UNIT)


def test_missing_slice_helper_directs_operator_to_installer(monkeypatch, tmp_path):
    monkeypatch.setattr(cgroups, "HELPER", tmp_path / "missing")
    with pytest.raises(InvalidSetup, match="install-host-policy.py"):
        cgroups.check_host_policy()


def test_slice_policy_check_probes_helper_noninteractively(monkeypatch):
    source = Path(slice_helper.__file__)

    class InstalledHelper:
        def lstat(self):
            return SimpleNamespace(st_uid=0, st_mode=0o100755)

        def read_bytes(self):
            return source.read_bytes()

        def __str__(self):
            return "/usr/local/libexec/wb-attempt-slice"

    monkeypatch.setattr(cgroups, "HELPER", InstalledHelper())

    def run(*argv, **_):
        assert argv == (
            "/usr/bin/pkexec", "--disable-internal-agent", cgroups.HELPER, "stop", cgroups.PROBE_SLICE,
        )
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(cgroups, "run", run)
    with pytest.raises(InvalidSetup, match="slice authorization is unavailable"):
        cgroups.check_host_policy()


def test_shutdown_deadline_signals_every_worker_and_kills_remaining_namespace(monkeypatch):
    states = {
        "worker-1": {"Running": True, "ExitCode": 0, "OOMKilled": False},
        "worker-2": {"Running": True, "ExitCode": 0, "OOMKilled": False},
    }
    calls = []

    def docker(*argv, **_):
        calls.append(argv)
        _, _, signal, name = argv
        if name == "worker-1":
            states[name]["Running"] = False
        if signal == "SIGKILL":
            states[name].update(Running=False, ExitCode=137)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(host, "inspect", states.get)
    monkeypatch.setattr(host, "docker", docker)
    monkeypatch.setattr(host.time, "monotonic", iter((100, 129, 130)).__next__)
    monkeypatch.setattr(host.time, "sleep", lambda _: None)
    started = []
    exits = host.stop_containers({"worker-1": "SIGTERM", "worker-2": "SIGTERM"}, on_stopping=started.append)
    assert started == [100]
    assert calls == [
        ("kill", "--signal", "SIGTERM", "worker-1"),
        ("kill", "--signal", "SIGTERM", "worker-2"),
        ("kill", "--signal", "SIGKILL", "worker-2"),
    ]
    assert exits["worker-1"]["forced"] is False
    assert exits["worker-2"] == {"code": 137, "oom_killed": False, "forced": True}


def test_queue_baseline_and_drain_use_different_terminal_failure_rules():
    metrics = {"queued": 0, "running": 0, "scheduled_retries": 0, "terminal_failures": 0}

    def check(require_clean):
        return queue_empty(json.dumps({"reports": metrics}), ["reports"], require_clean)

    assert check(True)
    metrics["terminal_failures"] = 1
    assert not check(True)
    assert check(False)
    metrics["scheduled_retries"] = 1
    assert not check(False)
    metrics["scheduled_retries"] = False
    with pytest.raises(InvalidSetup, match="nonnegative integer"):
        check(False)


def test_single_transition_lock(monkeypatch):
    monkeypatch.setattr("wb.runtime.lifecycle.TRANSITION_SOCKET", f"\0wb-test-{uuid4().hex}")
    with transition_lock():
        with pytest.raises(host.RuntimeFailure, match="transition holds the host lock"), transition_lock():
            pytest.fail("concurrent transition acquired the lock")
    with transition_lock():
        pass


def test_transition_lock_waits_for_release(monkeypatch):
    monkeypatch.setattr("wb.runtime.lifecycle.TRANSITION_SOCKET", f"\0wb-test-{uuid4().hex}")
    held = transition_lock()
    held.__enter__()
    release = threading.Timer(0.3, held.__exit__, (None, None, None))
    release.start()
    with transition_lock(wait=5):
        pass
    release.join()
    with transition_lock():
        with pytest.raises(host.RuntimeFailure, match="transition holds the host lock"), transition_lock(wait=0.3):
            pytest.fail("concurrent transition acquired the lock")
