from collections import Counter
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
from wb.dataset.model import ATTACHMENT_BANDS
from wb.postgresql import PostgreSQL
from wb.runtime.entry import ingress_revision
from wb.runtime.host import docker
from wb.runtime.lifecycle import Lifecycle
from wb.runtime.services import LOCAL_HTTP

MODE = os.environ.get("WB_RUNTIME_E2E")
LARGE_DATASETS = os.environ.get("WB_DATASET_E2E") == "1"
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


LARGE_SCALE_COUNTS = {
    "growth": (100, 2492, 2700, 400, 11_550, 21_500, 80_500, 322_000, 96_600, 6440, 1_610_000, 616_190),
    "enterprise": (1000, 17_372, 19_140, 4000, 88_750, 159_500, 608_500, 2_434_000, 730_200, 48_680,
                   12_170_000, 5_039_550),
}


def check_large_dataset(scale, manifest, database):
    counted = (
        "organisations", "users", "memberships", "roles", "customers", "projects", "work_orders",
        "tasks", "comments", "attachments", "activity_records", "notifications",
    )
    tables = {name: data["count"] for name, data in manifest["tables"].items()}
    assert tuple(tables[name] for name in counted) == LARGE_SCALE_COUNTS[scale]
    assert tables["notification_events"] == tables["notifications"]
    assert tables["reports"] == tables["tokens"] == 0
    if scale == "enterprise":
        bands = (34_076, 11_683, 2434, 487)
        parents = "7302|29208|12170"
        organisations = {"local": 900, "established": 99, "enterprise-largest": 1}
        largest = "8|24|1888|240|120|120|10000|20000|100000|62000|1922000"
    else:
        bands = (4508, 1546, 322, 64)
        parents = "966|3864|1610"
        organisations = {"local": 80, "established": 19, "growth-largest": 1}
        largest = "4|12|464|60|30|30|2000|4000|20000|12400|186000"
    assert Counter(item["sizeBytes"] for item in manifest["objects"]) == dict(zip(ATTACHMENT_BANDS, bands, strict=True))
    assert Counter(org["size"] for org in manifest["organisations"]) == organisations
    assert all({"visibleWorkOrderId", "hiddenWorkOrderId"} <= org["visibility"].keys()
               for org in manifest["organisations"])
    assert database.query("""
        SELECT count(project_id), count(work_order_id), count(task_id) FROM attachments;
    """).strip() == parents
    row = database.query("""
        WITH largest AS (SELECT max(id) AS id FROM organisations)
        SELECT count(*) FILTER (WHERE m.state = 'active' AND r.name = 'Administrator'),
               count(*) FILTER (WHERE m.state = 'active' AND r.name = 'Manager'),
               count(*) FILTER (WHERE m.state = 'active' AND r.name = 'Technician'),
               count(*) FILTER (WHERE m.state = 'active' AND r.name = 'Viewer'),
               count(*) FILTER (WHERE m.state = 'invited'), count(*) FILTER (WHERE m.state = 'suspended'),
               (SELECT count(*) FROM customers c WHERE c.organisation_id = (SELECT id FROM largest)),
               (SELECT count(*) FROM projects p WHERE p.organisation_id = (SELECT id FROM largest)),
               (SELECT count(*) FROM work_orders w WHERE w.organisation_id = (SELECT id FROM largest)),
               (SELECT count(*) FROM activity_records a WHERE a.organisation_id = (SELECT id FROM largest)
                   AND a.record_type = 'work_order' AND a.action = 'completed'),
               (SELECT count(*) FROM notification_events e WHERE e.organisation_id = (SELECT id FROM largest)
                   AND e.event = 'work_order_completed')
        FROM memberships m JOIN roles r ON r.id = m.role_id JOIN largest o ON o.id = m.organisation_id;
    """)
    assert row.strip() == largest


@pytest.mark.parametrize("scale", [
    "small",
    *[pytest.param(scale, marks=pytest.mark.skipif(
        MODE != "full" or not LARGE_DATASETS, reason="enable WB_RUNTIME_E2E=full and WB_DATASET_E2E=1 on the benchmark host",
    )) for scale in LARGE_SCALE_COUNTS],
])
def test_restore_verified_dataset(tmp_path, monkeypatch, scale):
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
    dataset_selected = [*selected, "--scale", scale] if scale != "small" else selected
    common = ["--root", str(root), "--state-dir", str(state)]

    def wb(command, *args):
        monkeypatch.setattr("sys.argv", ["wb", *command.split(), *common, *args])
        assert main() == 0

    wb("build", *selected)
    try:
        wb("prepare", *dataset_selected)
        wb("reset", *dataset_selected)
        record = json.loads((state / "active.json").read_text())
        snapshot = Path(record["snapshot"])
        receipt = json.loads((snapshot / "receipt.json").read_text())
        assert receipt["dataset"]["scale"] == scale
        assert receipt["dataset"]["databaseBytes"] > 0
        if scale == "enterprise":
            assert receipt["dataset"]["databaseBytes"] > receipt["dataset"]["sharedBuffersBytes"] == 4 * 1024**3
        assert receipt["dataset"]["timings"]["vacuumAnalyzeSeconds"] > 0
        assert receipt["snapshotId"] != record["id"]
        assert not docker("ps", "--filter", f"label=wb.runtime={record['id']}", "-q").stdout
        wb("start", *dataset_selected)
        timing = json.loads((state / "attempts" / record["id"] / "restore.json").read_text())
        assert timing["restoreToReadySeconds"] >= timing["offlineRestoreSeconds"] > 0
        assert timing["restoredDatasetChecksSeconds"] > 0
        canonical = json.loads((snapshot.parent / "canonical/receipt.json").read_text())
        assert timing["archiveBytes"] == canonical["archiveBytes"] | receipt["archiveBytes"]
        assert timing["deltaApplySeconds"] > 0
        if scale == "small":
            wb("dataset verify")
            wb("stop")
            wb("start", *selected)
            fresh = json.loads((state / "active.json").read_text())
            assert fresh["id"] != record["id"] and fresh["snapshot"] == record["snapshot"]
        else:
            manifest = json.loads((snapshot / "dataset-manifest.json").read_text())
            database = PostgreSQL(f"wb-{record['id']}-postgresql", "wb", "wb_admin")
            check_large_dataset(scale, manifest, database)
    finally:
        if (state / "active.json").exists():
            wb("stop", "--skip-drain")
