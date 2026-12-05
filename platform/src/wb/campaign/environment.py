"""Allowlisted benchmark host and preflight evidence."""

from pathlib import Path
import os
from shutil import disk_usage
import time

from wb.runtime.cgroups import cpu_set, require_whole_cores
from wb.runtime.host import InvalidSetup, check_host, run

CPU = Path("/sys/devices/system/cpu")
DOCKER_PINS = {
    "docker.io": "29.1.3-0ubuntu4.1", "containerd": "2.2.2-0ubuntu1.2", "runc": "1.4.0-0ubuntu1",
    "docker-buildx": "0.30.1-0ubuntu1", "docker-compose-v2": "2.40.3+ds1-0ubuntu1",
}
GROUPS = {"application": "0-5,12-17", "support": "6-11,18-23"}


def read(path):
    return path.read_text().strip() if path.is_file() else None


def output(*args):
    return run(*args).stdout.decode().strip()


def fingerprint():
    info = Path("/proc/cpuinfo").read_text().splitlines()
    return {
        "bootId": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "kernel": os.uname().release,
        "os": read(Path("/etc/os-release")),
        "processor": next(line.split(":", 1)[1].strip() for line in info if line.startswith("model name")),
        "memoryKiB": int(next(line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines()
                              if line.startswith("MemTotal:"))),
        "microcode": sorted({line.split(":", 1)[1].strip() for line in info if line.startswith("microcode")}),
        "bios": {name: read(Path("/sys/class/dmi/id") / name) for name in ("bios_vendor", "bios_version", "bios_date")},
        "smt": read(CPU / "smt/active"),
        "boost": read(CPU / "cpufreq/boost"),
        "governors": {path.parent.name: read(path) for path in sorted(CPU.glob("cpufreq/policy*/scaling_governor"))},
        "topology": {
            str(cpu): {field: read(CPU / f"cpu{cpu}" / field) for field in (
                "topology/thread_siblings_list", "cache/index3/shared_cpu_list", "cache/index3/size",
            )}
            for cpu in sorted(cpu_set(read(CPU / "online")))
        },
        "dockerPackages": dict(line.split("\t", 1) for line in output(
            "dpkg-query", "-W", "-f=${Package}\t${Version}\n", *DOCKER_PINS,
        ).splitlines()),
    }


def disk(path):
    source, filesystem = output("findmnt", "-n", "-o", "SOURCE,FSTYPE", "-T", path).split()
    # The root-owned Docker directory is often unsearchable by the operator.
    physical = output("lsblk", "-ndo", "PKNAME", source)
    model = output("lsblk", "-ndo", "MODEL", "/dev/" + physical)
    return {"device": physical, "source": source, "model": model, "filesystem": filesystem,
            "freeBytes": disk_usage(path).free}


def preflight(directory, minimum_bytes, *, runtime_state=None):
    check_host()
    host = fingerprint()
    if (host["dockerPackages"] != DOCKER_PINS or "Ryzen 9 9900X" not in host["processor"]
            or not 60_000_000 <= host["memoryKiB"] <= 65_000_000 or host["smt"] != "1" or host["boost"] != "1" or 'VERSION_ID="26.04"' not in host["os"]):
        raise InvalidSetup("host, OS, SMT, boost or Docker packages differ from the measurement protocol")
    for mask in GROUPS.values():
        require_whole_cores(mask)
        if any(cpu_set(host["topology"][str(cpu)]["cache/index3/shared_cpu_list"]) != cpu_set(mask)
               for cpu in cpu_set(mask)):
            raise InvalidSetup("the expected two L3 groups do not match the host")
    docker_root = output("docker", "info", "--format", "{{.DockerRootDir}}")
    disks = {"evidence": disk(directory), "docker": disk(docker_root)}
    if runtime_state is not None:
        disks["runtime"] = disk(runtime_state)
        if len({spec["source"] for spec in disks.values()}) != 1:
            raise InvalidSetup("Docker, campaign evidence and runtime state must share the benchmark filesystem")
    if any(spec["filesystem"] != "ext4" or "970 EVO Plus" not in spec["model"] for spec in disks.values()):
        raise InvalidSetup("Docker and campaign evidence must use the benchmark ext4 NVMe")
    if len({spec["device"] for spec in disks.values()}) != 1:
        raise InvalidSetup("Docker and campaign evidence must share the benchmark drive")
    if min(spec["freeBytes"] for spec in disks.values()) < minimum_bytes:
        raise InvalidSetup(f"campaign needs at least {minimum_bytes} free bytes for snapshots, restores and evidence")
    # Captured before calibration and again in the attempt telemetry.
    host.update(disks=disks, uptimeSeconds=float(Path("/proc/uptime").read_text().split()[0]),
                load=os.getloadavg(), desktop=bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
                                                 or output("loginctl", "list-sessions", "--no-legend")),
                utcUnixNS=time.time_ns(), monotonicNS=time.monotonic_ns())
    return host
