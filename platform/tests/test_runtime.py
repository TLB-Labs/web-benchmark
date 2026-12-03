import json
from uuid import uuid4
from pathlib import Path
from types import SimpleNamespace

import pytest

from wb.runtime import cgroups, host
from wb.runtime.host import InvalidSetup
from wb.runtime.lifecycle import queue_empty, transition_lock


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
    memory = 4 * cgroups.GIB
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
    evidence = cgroups.AttemptSlice(slice_name, "0-1,12-13", memory).verify(["web", "worker", "nginx"])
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


def test_create_transient_system_slice_without_a_unit_file(monkeypatch):
    calls = []

    def run(*argv, **_):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=b"active\n")

    monkeypatch.setattr(cgroups, "run", run)
    monkeypatch.setattr(cgroups, "require_whole_cores", lambda _: None)
    unit = cgroups.AttemptSlice("wbabc.slice", "0-1,12-13", 4 * cgroups.GIB, sudo=True)
    unit.start()
    unit.stop()
    assert calls[0] == (
        "sudo", "-n", "busctl", "--system", "--allow-interactive-authorization=no", "call",
        *cgroups.MANAGER, "StartTransientUnit", "ssa(sv)a(sa(sv))", "wbabc.slice", "fail", "4",
        "AllowedCPUs", "ay", "2", "3", "48", "MemoryMax", "t", "4294967296",
        "MemorySwapMax", "t", "0", "CPUQuotaPerSecUSec", "t", "18446744073709551615", "0",
    )
    assert calls[-1] == ("sudo", "-n", "systemctl", "--no-ask-password", "stop", "wbabc.slice")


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
    exits = host.stop_containers({"worker-1": "SIGTERM", "worker-2": "SIGTERM"})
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
