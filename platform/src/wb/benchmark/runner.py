"""Execute a sealed attempt with the pinned local k6."""

from contextlib import suppress
from shutil import copyfile
import os
from pathlib import Path
import subprocess
import tomllib
from urllib.parse import urlsplit
from uuid import uuid4

from wb.benchmark.observations import summarize
from wb.benchmark.plan_io import encode, open_plan, runner_plan
from wb.benchmark.tokens import read_block
from wb.contract import contract_digest
from wb.runtime.services import digest_file

GENERATOR_CPUS = "9-10,21-22"
GROUP_ZERO = "0-5,12-17"
CAPS = {"cpuset.cpus.effective": GENERATOR_CPUS, "memory.max": str(8 * 1024**3), "memory.swap.max": "0"}


def pinned(root, tools_directory, filename):
    pins = tomllib.loads((root / "platform/k6/lock.toml").read_text())
    path = (tools_directory / filename).resolve()
    key = "binarySha256" if filename == "k6-wb" else "fixtureSha256"
    if digest_file(path) != pins[key]:
        raise ValueError(f"{filename} SHA-256 differs from the workload toolchain lock")
    return path, pins


def verify_caps(summary):
    cgroup = summary["cgroup"]
    return all(cgroup.get(key) == value for key, value in CAPS.items()) and cgroup.get("cpu.max", "").split()[:1] == ["max"]


def clean_delivery(summary):
    counts = summary["counts"]
    measured_cpu = [
        window["cores"] for window in summary["cpuWindows"]
        if window["toNS"] - window["fromNS"] >= 29_000_000_000
    ]
    if not measured_cpu:
        measured_cpu = [summary["cpuCoresAverage"] or float("inf")]
    return (
        verify_caps(summary) and counts["completed"] == summary["scheduled"] == counts["correct"]
        and not any(counts[key] for key in ("vuDrops", "deadlineDrops", "unobserved", "interrupted"))
        and max(summary["dispatchP99NS"].values(), default=float("inf")) <= 5_000_000
        and max(summary["sendP99NS"].values(), default=float("inf")) <= 5_000_000
        and max(measured_cpu) <= 3.2
    )


def run_attempt(root, plan_directory, output, tools_directory, url, *, block=None, container_name=None, after_execution=None):
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost") or parsed.path not in ("", "/")             or parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise ValueError("runner URL must be a loopback HTTP origin")
    plan_directory = plan_directory.resolve()
    output = output.absolute()
    plan = open_plan(plan_directory)
    if plan["contractSha256"] != contract_digest(root):
        raise ValueError("plan contract pin differs from this checkout")
    binary, pins = pinned(root, tools_directory, "k6-wb")
    fixture = plan["kind"] == "calibration"
    if not fixture:
        if block is None:
            raise ValueError("capacity replay requires an installed block bearer file")
        read_block(block, required=plan["users"], minimum=sum(p["seconds"] for p in plan["phases"]) + 60)
    if not {9, 10, 21, 22} <= os.sched_getaffinity(0):
        raise ValueError("generator CPU set is unavailable on this host")
    output.mkdir(mode=0o700, parents=True)
    name = container_name or f"wb-k6-{uuid4().hex}"
    script = output / "replay.js"
    copyfile(Path(__file__).with_name("replay.js"), script)
    arguments = [
        "docker", "run", "--rm", "--init", "--name", name, "--network", "host", "--cgroupns", "private",
        "--cpuset-cpus", GENERATOR_CPUS, "--memory", "8g", "--memory-swap", "8g", "--read-only", "--pull=never",
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--env", "WB_SLOT_TRACE=/out", "--env", f"WB_BASE_URL={url.rstrip('/')}",
        "--env", f"WB_FIXTURE={int(fixture)}", "--env", "GOMAXPROCS=4",
        "-v", f"{binary}:/bin/k6-wb:ro",
        "-v", f"{output}:/out:rw",
    ]
    if not fixture:
        arguments.extend(("-v", f"{block.resolve()}:/private/block.json:ro"))
    try:
        with runner_plan(plan_directory, plan, output) as staged, (output / "k6.log").open("w") as log:
            result = subprocess.run(
                [*arguments, "-v", f"{staged}:/plan:ro", pins["goImage"], "/bin/k6-wb", "run", "--quiet",
                 "--no-usage-report", "--summary-mode=disabled", "/out/replay.js"],
                stdout=log, stderr=subprocess.STDOUT, check=False,
                timeout=sum(p["seconds"] for p in plan["phases"]) + 180,
            )
        exit_code = result.returncode
    except subprocess.TimeoutExpired:
        exit_code = 124
    except KeyboardInterrupt:
        exit_code = 130
    finally:
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(["docker", "rm", "--force", name], capture_output=True, timeout=15)
    if after_execution is not None:
        after_execution(exit_code)
    phases = [summarize(output, phase) for phase in plan["phases"]]
    receipt = {
        "version": 1, "attemptId": output.name, "planSha256": plan["sha256"],
        "k6Sha256": pins["binarySha256"], "k6Source": pins["commit"],
        "replaySha256": digest_file(script), "exitCode": exit_code, "phases": phases,
    }
    (output / "attempt.json").write_text(encode(receipt), encoding="utf-8")
    return receipt
