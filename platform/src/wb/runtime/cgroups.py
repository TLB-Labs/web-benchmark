from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
import stat

from wb.runtime.host import CGROUP, InvalidSetup, RuntimeFailure, inspect, run, wait_for
from wb.runtime.slice_helper import ALLOCATIONS, cpu_set

HELPER = Path("/usr/local/libexec/wb-attempt-slice")
INSTALL_HINT = 'run sudo /usr/bin/python3 -I platform/scripts/install-host-policy.py --user "$(id -un)"'
# Reserved for the authorization probe; attempt slices use random names.
PROBE_SLICE = "wb" + "0" * 24 + ".slice"


def check_host_policy():
    try:
        info = HELPER.lstat()
        source = files("wb.runtime").joinpath("slice_helper.py")
        installed = (
            stat.S_ISREG(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o755
            and HELPER.read_bytes() == source.read_bytes()
        )
    except OSError:
        installed = False
    if not installed:
        raise InvalidSetup(f"Web Benchmark slice helper is missing or outdated; {INSTALL_HINT}")

    # pkcheck cannot pass the program detail from an untrusted caller, so probe the real path:
    # a non-interactive pkexec stop of a reserved, never-started slice name is a no-op.
    result = run("/usr/bin/pkexec", "--disable-internal-agent", HELPER, "stop", PROBE_SLICE, check=False)
    if result.returncode:
        raise InvalidSetup(f"Web Benchmark slice authorization is unavailable; {INSTALL_HINT}")


def slice_command(*args):
    check_host_policy()
    return run("/usr/bin/pkexec", "--disable-internal-agent", HELPER, *args, check=False)


class ContainerExited(RuntimeFailure):
    """A container exited before its limits could be sampled."""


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
    allocation: str

    def start(self):
        require_whole_cores(ALLOCATIONS[self.allocation][0])
        result = slice_command("start", self.name, self.allocation)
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
        stopped = slice_command("stop", self.name)
        if stopped.returncode:
            raise RuntimeFailure(f"cannot stop slice {self.name}: {stopped.stderr.decode().strip()}")

    def verify(self, names):
        mask, memory = ALLOCATIONS[self.allocation]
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
                    "limits": verify_limits(CGROUP, path, self.name, cpu_set(mask), memory),
                }
                current = inspect(name)
                if not current or not current["Running"] or current["Pid"] != pid:
                    raise ContainerExited(f"{name} stopped or changed PID during readback")
            except (OSError, ValueError, InvalidSetup) as error:
                raise InvalidSetup(f"{name} has invalid cgroup limits: {error}") from None
        return evidence


class CiPlacement:
    """Hosted smoke runs lack the benchmark machine's slice and CPU topology."""

    name = None

    def start(self):
        pass

    def stop(self):
        pass

    def verify(self, names):
        for name in names:
            state = inspect(name)
            if not state or not state["Running"]:
                raise ContainerExited(f"{name} is not running at the resource check")
        return {"ciWithoutSlice": True}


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
