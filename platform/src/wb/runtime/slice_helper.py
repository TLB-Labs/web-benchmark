#!/usr/bin/python3 -I
"""Root-owned entry point for starting and stopping Web Benchmark attempt slices."""

import os
import re
import subprocess
import sys

GIB = 1024 ** 3
ALLOCATIONS = {
    "baseline": ("0-5,12-17", 4 * GIB),
    "core-scaling": ("0-1,12-13", 4 * GIB),
    "memory-scaling": ("0-5,12-17", GIB),
}


def cpu_set(value):
    cpus = set()
    for group in value.split(","):
        limits = group.split("-", 1)
        cpus.update(range(int(limits[0]), int(limits[-1]) + 1))
    return cpus


def systemd_command(*argv):
    return subprocess.run(
        argv, check=True, capture_output=True, text=True, timeout=30,
        env={"LANG": "C", "PATH": "/usr/bin"},
    ).stdout


def operate(args, run=systemd_command):
    if len(args) < 2 or not re.fullmatch(r"wb[0-9a-f]{24}\.slice", args[1]):
        raise ValueError("expected a Web Benchmark attempt slice name")
    operation, name, *options = args
    if operation == "start" and len(options) == 1 and options[0] in ALLOCATIONS:
        mask, memory = ALLOCATIONS[options[0]]
        cpus = cpu_set(mask)
        bitmap = sum(1 << cpu for cpu in cpus).to_bytes(max(cpus) // 8 + 1, "little")
        run(
            "/usr/bin/busctl", "--system", "--allow-interactive-authorization=no", "call",
            "org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager",
            "StartTransientUnit", "ssa(sv)a(sa(sv))", name, "fail", "4",
            "AllowedCPUs", "ay", str(len(bitmap)), *(str(byte) for byte in bitmap),
            "MemoryMax", "t", str(memory), "MemorySwapMax", "t", "0",
            "CPUQuotaPerSecUSec", "t", str(2 ** 64 - 1), "0",
        )
    elif operation == "stop" and not options:
        info = run(
            "/usr/bin/systemctl", "--system", "--no-pager", "show",
            "--property=Id,Transient,ActiveState", name,
        )
        properties = dict(line.split("=", 1) for line in info.splitlines())
        if properties.get("ActiveState") == "inactive":
            return
        if properties.get("Id") != name or properties.get("Transient") != "yes":
            raise ValueError("refusing to stop a unit outside the Web Benchmark transient slice namespace")
        run("/usr/bin/systemctl", "--system", "--no-ask-password", "stop", name)
    else:
        raise ValueError("expected start SLICE ALLOCATION or stop SLICE")


if __name__ == "__main__":
    if os.geteuid() != 0:
        sys.exit("the slice helper must run as root")
    try:
        operate(sys.argv[1:])
    except subprocess.CalledProcessError as error:
        sys.exit(error.stderr.strip() or f"systemd operation failed (exit {error.returncode})")
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
