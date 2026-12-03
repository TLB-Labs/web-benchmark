import json
import os
from pathlib import Path
import shutil
import socket
import tomllib
from urllib.error import HTTPError
from urllib.request import Request

import pytest
from ruamel.yaml import YAML

from wb.cli import main
from wb.runtime.entry import ingress_revision
from wb.runtime.host import docker
from wb.runtime.lifecycle import Lifecycle
from wb.runtime.services import LOCAL_HTTP

MODE = os.environ.get("WB_RUNTIME_E2E")
ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures"

pytestmark = [
    pytest.mark.benchmark_host,
    pytest.mark.skipif(MODE not in ("transport", "full"), reason="needs exclusive fixed ports and Docker on the benchmark host"),
]


class TransportOnlySlice:
    # Real containers exercise the complete lifecycle on hosts where system slice authorization is unavailable.
    name = "system.slice"

    def start(self):
        pass

    def verify(self, names):
        return {"transport_only": list(names)}

    def stop(self):
        pass


def fixture_manifest(root, protocol):
    yaml = YAML(typ="safe")
    data = yaml.load((FIXTURES / "valid-entry.yaml").read_text())
    data["id"] = protocol
    fixtures = root / "runtime-fixture"
    shutil.copytree(FIXTURES / "runtime", fixtures, dirs_exist_ok=True)
    data["build"].update({
        "dependencyManifests": ["runtime-fixture/artifacts.toml"],
        "dependencyLocks": ["runtime-fixture/artifacts.toml"],
        "artifactLock": "runtime-fixture/artifacts.toml",
        "baseImages": {"runtime": {
            "image": "docker.io/library/python", "platform": "linux/amd64",
            "digest": "sha256:080b4f1282edb604b21e61dfca35d1d215ed6cd1c17de27ccfc34e6fadc4ee49",
        }},
    })
    data["images"]["app"].update({
        "context": "runtime-fixture", "dockerfile": "runtime-fixture/Dockerfile", "args": {},
    })
    nginx = tomllib.loads((root / "platform/services.lock.toml").read_text())["nginx"]
    data["images"]["nginx"].update({
        "image": nginx["image"], "digest": nginx["digest"], "configRevision": ingress_revision(protocol),
    })
    argv = ["python", "/fixture.py"]
    data["processes"]["web"].update({
        "argv": [*argv, protocol], "protocol": protocol, "stopSignal": "SIGQUIT" if protocol == "fastcgi" else "SIGTERM",
    })
    data["processes"]["workers"]["jobs"]["argv"] = [*argv, "worker"]
    data["processes"]["nginx"]["template"] = protocol
    data["services"]["redis"] = protocol == "fastcgi"
    data["bookkeeping"].update({"command": {"image": "app", "argv": [*argv, "bookkeeping"]}, "migrationInputs": []})
    data["bookkeeping"].update({"excludedTables": {}, "excludedSequences": [], "rowLevelSecurity": []})
    data["queue"].update({"names": ["jobs"], "inspect": {"image": "app", "argv": [*argv, "inspect"]}})
    data["environment"]["web"]["settings"] = {}
    data["resources"]["idiomatic-production"]["core-scaling"]["workerReplicas"]["jobs"] = 2
    path = fixtures / f"{protocol}.yaml"
    yaml.dump(data, path)
    return str(path.relative_to(root))


@pytest.mark.parametrize("protocol", ["http", "fastcgi"])
def test_full_lifecycle_and_ingress(tmp_path, monkeypatch, protocol):
    if MODE == "transport":
        monkeypatch.setattr(Lifecycle, "slice", lambda *_: TransportOnlySlice())
    root = tmp_path / "checkout"
    (root / "platform").mkdir(parents=True)
    shutil.copytree(ROOT / "schema", root / "schema")
    for name in ("toolchain.lock.toml", "services.lock.toml"):
        shutil.copyfile(ROOT / "platform" / name, root / "platform" / name)
    entry = fixture_manifest(root, protocol)
    state = tmp_path / "state"
    common = ["--root", str(root), "--state-dir", str(state)]
    selected = [entry, "--allocation", "core-scaling"]

    def wb(command, *args, expected=0):
        monkeypatch.setattr("sys.argv", ["wb", command, *common, *args])
        assert main() == expected

    wb("provision", *(["--stage-only"] if MODE == "transport" else []))
    wb("build", *selected)
    wb("build", *selected)
    try:
        wb("prepare", *selected, "--smoke")
        wb("prepare", *selected, "--smoke")
        wb("reset", *selected)
        record = json.loads((state / "active.json").read_text())
        wb("reset", *selected)
        assert json.loads((state / "active.json").read_text())["id"] == record["id"]
        wb("start", *selected, "--smoke")
        wb("start", *selected, "--smoke")
        password = json.loads((Path(record["snapshot"]) / "credentials.json").read_text())["runtime"]
        psql = (
            "exec", "--env", "PGPASSWORD", f"wb-{record['id']}-postgresql", "psql", "-XAt",
            "-h", "127.0.0.1", "-U", "wb_entry", "-d", "wb",
        )
        result = docker(*psql, "-c", "SELECT count(*) FROM permissions", env={"PGPASSWORD": password})
        assert result.stdout.strip() == b"14"
        denied = docker(*psql, "-c", "CREATE TABLE probe (id int)", env={"PGPASSWORD": password}, check=False)
        assert denied.returncode and b"permission denied" in denied.stderr

        def request(path, data=None, content_type=None):
            req = Request(f"http://127.0.0.1:18080{path}", data=data)
            if content_type:
                req.add_header("Content-Type", content_type)
            try:
                result = LOCAL_HTTP.open(req, timeout=10)
            except HTTPError as error:
                result = error
            with result:
                return result.status, result.headers.get_content_type(), result.read()

        assert request("/_bench/live")[0] == request("/_bench/ready")[0] == 204
        assert len(request("/")[2]) == 32
        boundary = b"fixture"
        prefix = (
            b"--fixture\r\nContent-Disposition: form-data; name=\"parentType\"\r\n\r\nwork-order\r\n"
            b"--fixture\r\nContent-Disposition: form-data; name=\"parentId\"\r\n\r\n1\r\n"
            b"--fixture\r\nContent-Disposition: form-data; name=\"file\"; filename=\"fixture.txt\"\r\n"
            b"Content-Type: text/plain\r\n\r\n"
        )
        upload = prefix + b"x" * 10_000_000 + b"\r\n--" + boundary + b"--\r\n"
        assert request("/upload", upload, "multipart/form-data; boundary=fixture")[2] == str(len(upload)).encode()
        assert request("/app-too-large")[2] == b'{"from":"entry"}'
        for status, result in [
            (413, request("/upload", bytes(10_065_537))), (504, request("/slow")),
        ]:
            assert result[:2] == (status, "application/problem+json")
            assert json.loads(result[2])["status"] == status
        with socket.create_connection(("127.0.0.1", 18080), timeout=3) as client:
            client.sendall(b"GET / HTTP/1.1\r\nBad Header without a colon\r\nConnection: close\r\n\r\n")
            result = client.makefile("rb").read()
        assert b"400 Bad Request" in result and b"application/problem+json" in result and b'"status":400' in result

        directory = state / "attempts" / record["id"]
        assert len(list(directory.glob("wb-*-worker-*/ready"))) == 2
        assert (directory / "cgroups-before-warmup.json").is_file()
        wb("stop")
        assert (directory / "cgroups-after-drain.json").is_file()
        exits = json.loads((directory / "teardown.json").read_text())["exits"]
        assert all(not item["forced"] for item in exits.values())
        access = [json.loads(line) for line in (directory / f"{record['ingress']}.log").read_text().splitlines()]
        assert {204, 200, 400, 413, 504} <= {line["status"] for line in access}

        wb("start", *selected, "--smoke")
        next_record = json.loads((state / "active.json").read_text())
        assert next_record["id"] != record["id"]
        docker("kill", next_record["web"])
        assert request("/")[0:2] == (502, "application/problem+json")
        if MODE == "full":
            wb("stop", "--skip-drain", expected=1)
        else:
            wb("stop", "--skip-drain")
        wb("stop")
    finally:
        if (state / "active.json").exists():
            wb("stop", "--skip-drain")


def test_restore_verified_small_dataset(tmp_path, monkeypatch):
    if MODE == "transport":
        monkeypatch.setattr(Lifecycle, "slice", lambda *_: TransportOnlySlice())
    root = tmp_path / "checkout"
    (root / "platform").mkdir(parents=True)
    shutil.copytree(ROOT / "schema", root / "schema")
    shutil.copytree(ROOT / "contract", root / "contract")
    for name in ("toolchain.lock.toml", "services.lock.toml", "uv.lock"):
        shutil.copyfile(ROOT / "platform" / name, root / "platform" / name)
    entry = fixture_manifest(root, "http")
    state = tmp_path / "state"
    selected = [entry, "--allocation", "core-scaling"]
    common = ["--root", str(root), "--state-dir", str(state)]

    def wb(command, *args):
        monkeypatch.setattr("sys.argv", ["wb", *command.split(), *common, *args])
        assert main() == 0

    wb("build", *selected)
    try:
        wb("prepare", *selected)
        wb("reset", *selected)
        record = json.loads((state / "active.json").read_text())
        snapshot = Path(record["snapshot"])
        receipt = json.loads((snapshot / "receipt.json").read_text())
        assert receipt["dataset"]["scale"] == "small"
        assert receipt["dataset"]["databaseBytes"] > 0
        assert receipt["dataset"]["timings"]["vacuumAnalyzeSeconds"] > 0
        assert receipt["snapshotId"] != record["id"]
        assert not docker("ps", "--filter", f"label=wb.runtime={record['id']}", "-q").stdout
        wb("start", *selected)
        timing = json.loads((state / "attempts" / record["id"] / "restore.json").read_text())
        assert timing["restoreToReadySeconds"] >= timing["offlineRestoreSeconds"] > 0
        assert timing["restoredDatasetChecksSeconds"] > 0
        assert timing["archiveBytes"] == receipt["archiveBytes"]
        wb("dataset verify")
        wb("stop")
        wb("start", *selected)
        fresh = json.loads((state / "active.json").read_text())
        assert fresh["id"] != record["id"] and fresh["snapshot"] == record["snapshot"]
    finally:
        if (state / "active.json").exists():
            wb("stop", "--skip-drain")
