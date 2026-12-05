from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
import subprocess
import tempfile
import time
import tomllib
import uuid


class PostgreSQLError(ValueError):
    pass


class PostgreSQLObserverUnavailable(PostgreSQLError):
    """The Docker transport is unavailable before it can run an observation."""


def docker(*arguments: str, input: str | None = None, timeout: int = 120) -> str:
    try:
        result = subprocess.run(
            ["docker", *arguments], input=input, capture_output=True, text=True,
            encoding="utf-8", timeout=timeout,
        )
    except FileNotFoundError:
        raise PostgreSQLObserverUnavailable("Docker is required to use the pinned PostgreSQL tools.") from None
    except subprocess.TimeoutExpired:
        raise PostgreSQLError(f"docker {arguments[0]} timed out after {timeout}s") from None
    if result.returncode:
        if arguments[0] == "exec" and any(message in result.stderr.lower() for message in (
            "cannot connect to the docker daemon", "permission denied while trying to connect",
            "failed to connect to the docker api", "failed to connect to the docker daemon",
        )):
            raise PostgreSQLObserverUnavailable("The Docker transport for PostgreSQL is unavailable.")
        raise PostgreSQLError(result.stderr.strip() or f"docker {arguments[0]} exited {result.returncode}")
    return result.stdout


def postgresql_image(root: Path) -> str:
    with (root / "platform/services.lock.toml").open("rb") as lock:
        postgres = tomllib.load(lock)["postgresql"]
    return f"{postgres['image']}@{postgres['digest']}"


@dataclass(frozen=True)
class PostgreSQL:
    container: str
    database: str
    user: str

    def verify_image(self, root: Path) -> None:
        image = postgresql_image(root)
        expected = docker("image", "inspect", "--format", "{{.Id}}", image)
        actual = docker("container", "inspect", "--format", "{{.Image}}", self.container)
        if actual != expected:
            raise PostgreSQLError(f"{self.container}: expected PostgreSQL image {image}")

    def psql_arguments(self) -> tuple[str, ...]:
        return (
            "exec", "-i", self.container, "psql", "--no-psqlrc", "--no-password",
            "--username", self.user, "--dbname", self.database, "--set", "ON_ERROR_STOP=1",
        )

    def psql(self, *arguments: str, input: str | None = None) -> str:
        return docker(*self.psql_arguments(), *arguments, input=input)

    def execute(self, sql: str, *variables: str) -> str:
        return self.psql("--quiet", "--single-transaction", *variables, "--file", "-", input=sql)

    def query(self, sql: str, *variables: str) -> str:
        return self.psql("--tuples-only", "--no-align", *variables, "--file", "-", input=sql)

    @contextmanager
    def copy_session(self, *, stdin=subprocess.PIPE, stdout=subprocess.PIPE):
        """Run one psql session with streamed COPY input or output."""
        arguments = [
            "docker", *self.psql_arguments(),
            "--quiet", "--tuples-only", "--no-align", "--file", "-",
        ]
        with tempfile.TemporaryFile() as errors:
            with subprocess.Popen(arguments, stdin=stdin, stdout=stdout, stderr=errors) as process:
                try:
                    yield process
                except BrokenPipeError:
                    # psql's error is more useful than the write failure.
                    pass
                except BaseException:
                    process.kill()
                    raise
                if process.stdin and not process.stdin.closed:
                    with suppress(BrokenPipeError):
                        process.stdin.close()
                if process.wait():
                    errors.seek(0)
                    raise PostgreSQLError(errors.read().decode("utf-8", errors="replace").strip()
                                          or "psql COPY session failed")


@contextmanager
def fresh_postgresql(
    root: Path, *, database: str = "postgres", user: str = "postgres", publish: bool = False, image: str | None = None
) -> Iterator[PostgreSQL]:
    name = f"wb-schema-{uuid.uuid4().hex}"
    arguments = ["--publish", "127.0.0.1::5432"] if publish else []
    # The internal socket is only accessible through Docker. TCP retains the
    # image's password authentication even for this disposable server.
    try:
        docker(
            "run", "--detach", "--name", name, "--platform", "linux/amd64",
            "--tmpfs", "/var/lib/postgresql", "--env", f"POSTGRES_USER={user}",
            "--env", f"POSTGRES_PASSWORD={uuid.uuid4().hex}", "--env", f"POSTGRES_DB={database}",
            "--env", "POSTGRES_INITDB_ARGS=--locale=C.UTF-8 --encoding=UTF8 --auth-host=scram-sha-256",
            *arguments, image or postgresql_image(root),
        )
    except PostgreSQLError:
        # Docker can create a container and still fail to start it.
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(["docker", "rm", "--force", "--volumes", name], capture_output=True, timeout=15)
        raise

    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                docker("exec", name, "pg_isready", "--host", "127.0.0.1", "--username", user, timeout=5)
                break
            except PostgreSQLError:
                time.sleep(0.25)
        else:
            raise PostgreSQLError(f"PostgreSQL did not become ready:\n{docker('logs', name)}")
        yield PostgreSQL(name, database, user)
    finally:
        docker("rm", "--force", "--volumes", name, timeout=15)
