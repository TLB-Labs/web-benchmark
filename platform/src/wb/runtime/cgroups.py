from dataclasses import dataclass
from pathlib import Path

from wb.runtime.host import CGROUP, InvalidSetup, RuntimeFailure, inspect, run, wait_for

GIB = 1024 ** 3
ALLOCATIONS = {
    "baseline": ("0-5,12-17", 4 * GIB),
    "core-scaling": ("0-1,12-13", 4 * GIB),
    "memory-scaling": ("0-5,12-17", GIB),
}
MANAGER = (
    "org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager",
)


class ContainerExited(RuntimeFailure):
    """A container exited before its limits could be sampled."""


def cpu_set(value):
    cpus = set()
    for group in value.split(","):
        limits = group.split("-", 1)
        cpus.update(range(int(limits[0]), int(limits[-1]) + 1))
    return cpus


def require_whole_cores(mask, topology=Path("/sys/devices/system/cpu")):
    wanted = cpu_set(mask)
    online = cpu_set((topology / "online").read_text().strip())
    if not wanted <= online:
        raise InvalidSetup(f"requested CPUs {mask} are unavailable")
    for cpu in sorted(wanted):
        siblings = cpu_set((topology / f"cpu{cpu}/topology/thread_siblings_list").read_text().strip())
        if len(siblings) != 2 or not siblings <= wanted:
            raise InvalidSetup(f"requested CPUs {mask} omit an SMT sibling of CPU {cpu}")


@dataclass(frozen=True)
class AttemptSlice:
    name: str
    cpus: str
    memory: int
    sudo: bool = False

    @property
    def prefix(self):
        return ("sudo", "-n") if self.sudo else ()

    def start(self):
        require_whole_cores(self.cpus)
        cpus = cpu_set(self.cpus)
        bitmap = sum(1 << cpu for cpu in cpus).to_bytes(max(cpus) // 8 + 1, "little")
        result = run(
            *self.prefix, "busctl", "--system", "--allow-interactive-authorization=no", "call",
            *MANAGER, "StartTransientUnit", "ssa(sv)a(sa(sv))", self.name, "fail", "4",
            "AllowedCPUs", "ay", str(len(bitmap)), *(str(byte) for byte in bitmap),
            "MemoryMax", "t", str(self.memory), "MemorySwapMax", "t", "0",
            "CPUQuotaPerSecUSec", "t", str(2 ** 64 - 1), "0", check=False,
        )
        if result.returncode:
            raise InvalidSetup(f"cannot create transient slice {self.name}: {result.stderr.decode().strip()}")
        wait_for(
            f"{self.name} to become active",
            lambda: run("systemctl", "is-active", "--quiet", self.name, check=False).returncode == 0,
            timeout=10,
        )

    def stop(self):
        result = run(
            "systemctl", "show", "--property=ActiveState", "--value", self.name, check=False,
        )
        if result.stdout.strip() == b"inactive":
            return
        stopped = run(*self.prefix, "systemctl", "--no-ask-password", "stop", self.name, check=False)
        if stopped.returncode:
            raise RuntimeFailure(f"cannot stop slice {self.name}: {stopped.stderr.decode().strip()}")

    def verify(self, names):
        evidence = {}
        for name in names:
            state = inspect(name)
            if not state or not state["Running"]:
                raise ContainerExited(f"{name} is not running at the resource check")
            pid = state["Pid"]
            try:
                path = pid_cgroup(pid)
                evidence[name] = {
                    "pid": pid,
                    "limits": verify_limits(CGROUP, path, self.name, cpu_set(self.cpus), self.memory),
                }
                current = inspect(name)
                if not current or not current["Running"] or current["Pid"] != pid:
                    raise ContainerExited(f"{name} stopped or changed PID during readback")
            except (OSError, ValueError, InvalidSetup) as error:
                raise InvalidSetup(f"{name} has invalid cgroup limits: {error}") from None
        return evidence


def pid_cgroup(pid, proc=Path("/proc")):
    for line in (proc / str(pid) / "cgroup").read_text().splitlines():
        if line.startswith("0::/"):
            return Path(line.removeprefix("0::/"))
    raise InvalidSetup(f"PID {pid} has no cgroup v2 membership")


def verify_limits(root, path, slice_name, cpus, memory):
    slice_path = Path(slice_name)
    if slice_path not in path.parents:
        raise InvalidSetup(f"/{path} is outside /{slice_path}")
    if cpu_set((root / path / "cpuset.cpus.effective").read_text().strip()) != cpus:
        raise InvalidSetup(f"/{path} has the wrong effective CPU set")
    evidence = {}
    for node in (path, *path.parents):
        files = root / node
        limits = {
            name: (files / name).read_text().strip()
            for name in ("cpuset.cpus.effective", "memory.max", "memory.swap.max", "cpu.max")
            if node != Path(".") or (files / name).exists()
        }
        evidence[f"/{node}" if node != Path(".") else "/"] = limits
        if "cpu.max" in limits and limits["cpu.max"].split()[0] != "max":
            raise InvalidSetup(f"/{node} imposes a CPU quota")
        if node == slice_path:
            if limits["memory.max"] != str(memory) or limits["memory.swap.max"] != "0":
                raise InvalidSetup(f"/{node} has the wrong aggregate memory or swap cap")
            if cpu_set(limits["cpuset.cpus.effective"]) != cpus:
                raise InvalidSetup(f"/{node} has the wrong effective CPU set")
        elif slice_path in node.parents:
            if limits["memory.max"] != "max" or limits["memory.swap.max"] not in ("max", "0"):
                raise InvalidSetup(f"/{node} adds a per-container memory or swap cap")
        elif limits.get("memory.max", "max") != "max" and int(limits["memory.max"]) < memory:
            raise InvalidSetup(f"/{node} has a tighter inherited memory cap")
    return evidence
