import json
import os
import platform
from pathlib import Path
import socket
import subprocess
import time

HOST = "127.0.0.1"
PORTS = (18080, 18081, 19000, 5432, 6379, 9000)
CGROUP = Path("/sys/fs/cgroup")


class RuntimeFailure(Exception):
    """An operator-facing failure that can be reported without a traceback."""


class InvalidSetup(RuntimeFailure):
    """The attempt cannot be used because its setup did not match the contract."""


class CommandTimeout(RuntimeFailure):
    def __init__(self, executable):
        super().__init__(f"{executable} could not complete: TimeoutExpired")


class CommandExit(RuntimeFailure):
    def __init__(self, executable, returncode):
        super().__init__(f"{executable} command failed (exit {returncode})")
        self.returncode = returncode


def run(*argv, env=None, stdin=None, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, check=True):
    try:
        result = subprocess.run(
            argv, env=None if env is None else {**os.environ, **env}, stdin=stdin,
            stdout=stdout, stderr=stderr, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise CommandTimeout(Path(argv[0]).name) from None
    except OSError as error:
        raise RuntimeFailure(f"{argv[0]} could not complete: {type(error).__name__}") from None
    if check and result.returncode:
        # Commands such as psql and Docker can echo private bindings in errors.
        raise CommandExit(Path(argv[0]).name, result.returncode)
    return result


def docker(*args, **kwargs):
    return run("docker", *args, **kwargs)


def inspect(name):
    result = docker("container", "inspect", name, check=False)
    if result.returncode:
        if b"No such container" in result.stderr or b"No such object" in result.stderr:
            return None
        raise RuntimeFailure(f"cannot inspect container {name}")
    return json.loads(result.stdout)[0]["State"]


def check_host(*, ci_without_slice=False):
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        raise InvalidSetup("the runtime requires Linux amd64")
    engine = json.loads(docker("info", "--format", "{{json .}}").stdout)
    drivers = {"systemd", "cgroupfs"} if ci_without_slice else {"systemd"}
    if engine["CgroupDriver"] not in drivers or engine["CgroupVersion"] != "2":
        raise InvalidSetup("Docker must use the systemd cgroup driver with cgroup v2")
    endpoint = os.environ.get("DOCKER_HOST") or docker(
        "context", "inspect", "--format", '{{.Endpoints.docker.Host}}'
    ).stdout.decode().strip()
    if endpoint != "unix:///var/run/docker.sock" and endpoint != "unix:///run/docker.sock":
        raise InvalidSetup("use the benchmark host's local Docker system daemon")
    needed = {"cpu", "cpuset", "memory"}
    if not needed <= set((CGROUP / "cgroup.controllers").read_text().split()):
        raise InvalidSetup("the host must expose cpu, cpuset and memory cgroup controllers")


def check_ports():
    for port in PORTS:
        with socket.socket() as listener:
            try:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind((HOST, port))
                listener.listen(1)
            except OSError as error:
                raise InvalidSetup(f"reserved listener {HOST}:{port} is unavailable: {error.strerror}") from None


def wait_for(description, condition, timeout=60):
    deadline = time.monotonic() + timeout
    while True:
        if condition():
            return
        if time.monotonic() >= deadline:
            raise RuntimeFailure(f"timed out waiting for {description}")
        time.sleep(0.1)


def start_container(name, image, argv, *, options=(), env=None, owner, create_only=False):
    env = env or {}
    bindings = [part for key in env for part in ("--env", key)]
    command = ("create",) if create_only else ("run", "--detach")
    docker(
        *command, "--init", "--pull=never", "--platform=linux/amd64",
        "--network=host", "--restart=no", "--name", name,
        "--label", f"wb.runtime={owner}", "--log-driver=json-file", "--log-opt", "mode=blocking",
        *options, *bindings, image, *argv, env=env,
    )


def stop_containers(processes, *, on_stopping=None, on_signaled=None):
    """Signal a group of containers with one shared 30-second budget."""
    pending = set()
    exits = {}
    started_at = time.monotonic()
    deadline = started_at + 30
    if on_stopping is not None:
        on_stopping(started_at)
    for name, signal in processes.items():
        state = inspect(name)
        if state is None:
            continue
        pending.add(name)
        if state["Running"]:
            result = docker("kill", "--signal", signal, name, check=False)
            if result.returncode and inspect(name)["Running"]:
                raise RuntimeFailure(f"could not send {signal} to {name}")

    if on_signaled is not None:
        on_signaled()
    while pending:
        for name in list(pending):
            state = inspect(name)
            if not state["Running"]:
                exits[name] = {"code": state["ExitCode"], "oom_killed": state["OOMKilled"], "forced": False}
                pending.remove(name)
        if not pending or time.monotonic() >= deadline:
            break
        time.sleep(0.1)

    for name in pending:
        # Killing PID 1 of a private PID namespace also kills its remaining processes.
        docker("kill", "--signal", "SIGKILL", name, check=False)
        state = inspect(name)
        if state["Running"]:
            raise RuntimeFailure(f"could not kill {name}")
        exits[name] = {"code": state["ExitCode"], "oom_killed": state["OOMKilled"], "forced": True}
    return exits


def remove_containers(owner):
    names = docker("ps", "-aq", "--filter", f"label=wb.runtime={owner}").stdout.decode().split()
    if names:
        docker("rm", "--force", "--volumes", *names)


def mount(source, target, *, readonly=False, kind="bind"):
    return f"type={kind},source={source},target={target}" + (",readonly" if readonly else "")
