from datetime import UTC, datetime
from hashlib import file_digest, sha256
from hmac import digest as hmac_digest
import json
from pathlib import Path
import secrets
import shutil
import tarfile
import tempfile
import tomllib
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener, urlopen

from wb.postgresql import PostgreSQL
from wb.runtime.cgroups import AttemptSlice, check_host_policy, require_whole_cores
from wb.runtime.slice_helper import ALLOCATIONS, GIB
from wb.runtime.host import (
    HOST, InvalidSetup, RuntimeFailure, check_host, docker, inspect, mount, remove_containers, run,
    start_container, stop_containers, wait_for,
)

BUCKET = "web-benchmark"
REGION = "us-east-1"
POSTGRES_PORT = 5432
REDIS_PORT = 6379
S3_ENDPOINT = f"http://{HOST}:9000"
SERVICE_CAPS = {"postgresql": ("6-8,18-20", 16), "redis": ("11,23", 2), "rustfs": ("11,23", 4)}
VOLUME_PATH = {"postgresql": "/var/lib/postgresql", "redis": "/data", "rustfs": "/data"}
LOCAL_HTTP = build_opener(ProxyHandler({}))


def image_reference(pin):
    return f"{pin['image']}@{pin['digest']}"


def stage_image(image):
    args = ("image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image)
    result = docker(*args, check=False)
    if result.returncode:
        docker("pull", "--platform=linux/amd64", image, timeout=600)
        result = docker(*args)
    if result.stdout.strip() != b"linux/amd64":
        raise InvalidSetup(f"{image} did not resolve to linux/amd64")


def digest_file(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def stage_k6(root, state):
    artifact = tomllib.loads((root / "platform/toolchain.lock.toml").read_text())["external"]["k6"]
    target = state / "bin/k6"
    receipt = target.with_suffix(".json")
    recorded = json.loads(receipt.read_text()) if target.is_file() and receipt.is_file() else {}
    if recorded != {"archive": artifact["sha256"], "binary": digest_file(target) if target.is_file() else None}:
        target.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as directory:
            archive = Path(directory) / "k6.tar.gz"
            with urlopen(artifact["url"], timeout=60) as source, archive.open("wb") as output:
                shutil.copyfileobj(source, output)
            if digest_file(archive) != artifact["sha256"]:
                raise InvalidSetup("k6 archive SHA-256 does not match toolchain.lock.toml")
            with tarfile.open(archive) as bundle:
                path = f"k6-v{artifact['version']}-linux-amd64/k6"
                member = bundle.getmember(path)
                if not member.isfile():
                    raise InvalidSetup("k6 archive does not contain the expected executable")
                binary = Path(directory) / "k6"
                with bundle.extractfile(member) as source, binary.open("wb") as output:
                    shutil.copyfileobj(source, output)
                binary.chmod(0o755)
                binary.replace(target)
            receipt.write_text(json.dumps({"archive": artifact["sha256"], "binary": digest_file(target)}))
    if not run(target, "version").stdout.startswith(f"k6 v{artifact['version']} ".encode()):
        raise InvalidSetup("the staged k6 executable reports the wrong version")
    return target


def provision(root, state, pins, owner, check_slice):
    check_host()
    if check_slice:
        check_host_policy()
    for mask, _ in (*ALLOCATIONS.values(), *SERVICE_CAPS.values(), ("9-10,21-22", 8)):
        require_whole_cores(mask)
    version_argv = {
        "postgresql": ("postgres", "--version"), "redis": ("redis-server", "--version"),
        "rustfs": ("rustfs", "--version"), "nginx": ("nginx", "-v"),
    }
    for name, pin in pins.items():
        image = image_reference(pin)
        stage_image(image)
        result = docker(
            "run", "--rm", "--pull=never", "--network=none", "--entrypoint", version_argv[name][0],
            image, *version_argv[name][1:],
        )
        if pin["version"].encode() not in result.stdout + result.stderr:
            raise InvalidSetup(f"{name} image did not report version {pin['version']}")
    binary = stage_k6(root, state)
    if check_slice:
        probe = AttemptSlice(f"wb{owner}.slice", "core-scaling")
        name = f"wb-{owner}-probe"
        try:
            probe.start()
            start_container(
                name, image_reference(pins["nginx"]), ("60",), owner=owner,
                options=("--cgroup-parent", probe.name, "--entrypoint", "/bin/sleep"),
            )
            probe.verify([name])
        finally:
            remove_containers(owner)
            probe.stop()
    print(f"Staged PostgreSQL, Redis, RustFS, nginx and k6 ({binary}).")


def credentials():
    return {name: secrets.token_hex(24) for name in ("admin", "runtime", "redis", "s3_key", "s3_secret")}


class Services:
    def __init__(self, owner, directory, pins, redis, keys):
        self.owner = owner
        self.directory = directory
        self.pins = pins
        self.keys = keys
        self.names = ["postgresql", "rustfs"]
        if redis:
            self.names.append("redis")

    def name(self, service):
        return f"wb-{self.owner}-{service}"

    def image(self, service):
        return image_reference(self.pins[service])

    def database(self):
        return PostgreSQL(self.name("postgresql"), "wb", "wb_admin")

    def database_url(self, admin=False):
        role, key = ("wb_admin", "admin") if admin else ("wb_entry", "runtime")
        return f"postgresql://{role}:{self.keys[key]}@{HOST}:{POSTGRES_PORT}/wb"

    def bindings(self):
        result = {
            "WB_DATABASE_URL": self.database_url(),
            "WB_S3_ENDPOINT": S3_ENDPOINT, "WB_S3_REGION": REGION, "WB_S3_BUCKET": BUCKET,
            "WB_S3_ACCESS_KEY_ID": self.keys["s3_key"],
            "WB_S3_SECRET_ACCESS_KEY": self.keys["s3_secret"], "WB_S3_FORCE_PATH_STYLE": "true",
        }
        if "redis" in self.names:
            result["WB_REDIS_URL"] = f"redis://:{self.keys['redis']}@{HOST}:{REDIS_PORT}/0"
        return result

    def create_volumes(self):
        for service in self.names:
            docker("volume", "create", "--label", f"wb.runtime={self.owner}", self.name(service))
        # The RustFS image runs as uid/gid 10001 and does not fix host volume ownership.
        docker(
            "run", "--rm", "--network=none", "--pull=never", "--entrypoint", "/bin/chown",
            "--mount", mount(self.name("rustfs"), "/data", kind="volume"),
            self.image("nginx"), "10001:10001", "/data",
        )

    def start_service(self, service):
        env, argv = self.settings(service)
        cpus, gib = SERVICE_CAPS[service]
        require_whole_cores(cpus)
        memory = str(gib * GIB)
        options = [
            "--cpuset-cpus", cpus, "--memory", memory, "--memory-swap", memory,
            "--mount", mount(self.name(service), VOLUME_PATH[service], kind="volume"),
        ]
        if service == "postgresql":
            options += ["--shm-size", "1g"]
        if service == "redis":
            options += ["--mount", mount(self.directory / "redis.conf", "/etc/wb-redis.conf", readonly=True)]
        start_container(self.name(service), self.image(service), argv, options=options, env=env, owner=self.owner)

    def settings(self, service):
        match service:
            case "postgresql":
                env = {
                    "POSTGRES_USER": "wb_admin", "POSTGRES_PASSWORD": self.keys["admin"], "POSTGRES_DB": "wb",
                    "POSTGRES_INITDB_ARGS": "--locale=C.UTF-8 --encoding=UTF8 --auth-host=scram-sha-256",
                    "TZ": "UTC",
                }
                settings = {
                    "listen_addresses": HOST, "port": POSTGRES_PORT, "shared_buffers": "4GB",
                    "effective_cache_size": "12GB", "max_connections": 100, "reserved_connections": 7,
                    "superuser_reserved_connections": 3, "work_mem": "4MB", "max_wal_size": "4GB",
                    "checkpoint_timeout": "5min", "autovacuum": "on", "fsync": "on",
                    "full_page_writes": "on", "synchronous_commit": "on", "track_io_timing": "on",
                    "track_wal_io_timing": "on", "timezone": "UTC", "password_encryption": "scram-sha-256",
                }
                argv = ["postgres", *(item for key, value in settings.items() for item in ("-c", f"{key}={value}"))]
                return env, argv
            case "rustfs":
                return {
                    "RUSTFS_ADDRESS": f"{HOST}:9000", "RUSTFS_CONSOLE_ENABLE": "false",
                    "RUSTFS_ACCESS_KEY": self.keys["s3_key"], "RUSTFS_SECRET_KEY": self.keys["s3_secret"],
                    "RUSTFS_OBS_LOG_DIRECTORY": "/tmp/rustfs-logs",
                }, ["rustfs"]
            case "redis":
                password_hash = sha256(self.keys["redis"].encode()).hexdigest()
                conf = self.directory / "redis.conf"
                conf.write_text(
                    f'bind {HOST}\nport {REDIS_PORT}\nuser default on #{password_hash} ~* &* +@all\n'
                    'dir /data\nappendonly yes\nappendfsync everysec\nsave ""\n'
                    'maxmemory 1gb\nmaxmemory-policy noeviction\n'
                )
                return {}, ["redis-server", "/etc/wb-redis.conf"]

    def start(self, *, fresh=False):
        for service in self.names:
            self.start_service(service)
        wait_for("PostgreSQL TCP readiness", lambda: self.ready("postgresql", "pg_isready", "-h", HOST))
        if "redis" in self.names:
            wait_for("Redis TCP readiness", self.redis_ready)
        wait_for("RustFS signed S3 readiness", lambda: self.s3("GET", "/") == 200)
        status = self.s3("PUT" if fresh else "HEAD", f"/{BUCKET}")
        if status != 200:
            raise InvalidSetup(f"RustFS benchmark bucket check failed with HTTP status {status}")

    def ready(self, service, *argv):
        state = inspect(self.name(service))
        if not state or not state["Running"]:
            raise InvalidSetup(f"{service} exited before readiness")
        return docker("exec", self.name(service), *argv, check=False, timeout=5).returncode == 0

    def redis_ready(self):
        state = inspect(self.name("redis"))
        if not state or not state["Running"]:
            raise InvalidSetup("Redis exited before readiness")
        return docker(
            "exec", "--env", "REDISCLI_AUTH", self.name("redis"), "redis-cli", "-h", HOST, "PING",
            env={"REDISCLI_AUTH": self.keys["redis"]}, timeout=5, check=False,
        ).stdout.strip() == b"PONG"

    def s3(self, method, path):
        now = datetime.now(UTC)
        date, timestamp = now.strftime("%Y%m%d"), now.strftime("%Y%m%dT%H%M%SZ")
        scope = f"{date}/{REGION}/s3/aws4_request"
        headers = {
            "host": f"{HOST}:9000", "x-amz-content-sha256": sha256(b"").hexdigest(), "x-amz-date": timestamp,
        }
        signed = ";".join(headers)
        canonical_headers = "".join(f"{key}:{value}\n" for key, value in headers.items())
        canonical = "\n".join((method, path, "", canonical_headers, signed, headers["x-amz-content-sha256"]))
        message = "\n".join(("AWS4-HMAC-SHA256", timestamp, scope, sha256(canonical.encode()).hexdigest()))
        key = f"AWS4{self.keys['s3_secret']}".encode()
        for component in (date, REGION, "s3", "aws4_request"):
            key = hmac_digest(key, component.encode(), "sha256")
        signature = hmac_digest(key, message.encode(), "sha256").hex()
        headers["Authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self.keys['s3_key']}/{scope}, "
            f"SignedHeaders={signed}, Signature={signature}"
        )
        request = Request(S3_ENDPOINT + path, method=method, headers=headers, data=b"" if method == "PUT" else None)
        try:
            with LOCAL_HTTP.open(request, timeout=2) as response:
                return response.status
        except HTTPError as error:
            return error.code
        except (URLError, TimeoutError):
            return None

    def sql(self, statements):
        with tempfile.TemporaryFile() as source:
            source.write(statements.encode())
            source.seek(0)
            return docker(
                "exec", "-i", self.name("postgresql"), "psql", "-X", "-qAt",
                "-v", "ON_ERROR_STOP=1", "-U", "wb_admin", "-d", "wb", stdin=source,
            ).stdout

    def create_runtime_role(self, connections):
        self.sql(
            f"CREATE ROLE wb_entry LOGIN PASSWORD '{self.keys['runtime']}' CONNECTION LIMIT {connections};"
        )

    def stop(self):
        return stop_containers({self.name(name): "SIGTERM" for name in self.names})

    def remove_volumes(self):
        volumes = docker("volume", "ls", "-q", "--filter", f"label=wb.runtime={self.owner}").stdout.decode().split()
        if volumes:
            docker("volume", "rm", *volumes)

    def archive(self, service, file, *, restore=False):
        options = ["--mount", mount(self.name(service), "/data", kind="volume", readonly=not restore)]
        if restore:
            with file.open("rb") as source:
                docker(
                    "run", "--rm", "-i", "--pull=never", "--network=none", *options,
                    "--entrypoint", "/bin/tar", self.image("nginx"),
                    "-xpf", "-", "--numeric-owner", "-C", "/data", stdin=source, timeout=600,
                )
        else:
            with file.open("wb") as output:
                docker(
                    "run", "--rm", "--pull=never", "--network=none", *options,
                    "--entrypoint", "/bin/tar", self.image("nginx"),
                    "--numeric-owner", "--sort=name", "-cpf", "-", "-C", "/data", ".", stdout=output, timeout=600,
                )
