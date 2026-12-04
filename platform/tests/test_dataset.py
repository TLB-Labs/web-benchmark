from collections import Counter
from contextlib import contextmanager
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
import tomllib
from urllib.error import HTTPError
from uuid import uuid4

import bcrypt
from jsonschema import Draft202012Validator
import pytest
from ruamel.yaml import YAML

from wb.benchmark.catalog import Catalog
from wb.benchmark.planner import Planner
from wb.benchmark.schedule import phases
from wb.compliance_inputs import official_dataset
from wb.contract import contract_digest
from wb.dataset.model import ATTACHMENT_BANDS, email, password
from wb.dataset.storage import DatasetError, load
from wb.postgresql import PostgreSQLError, docker, fresh_postgresql
from wb.runtime.services import digest_file, image_reference
from wb.s3 import LOCAL_HTTP, S3
from wb.schema import apply_migrations

ROOT = Path(__file__).resolve().parents[2]
CLI = [sys.executable, "-c", "from wb.cli import main; raise SystemExit(main())"]
EXPECTED_COUNTS = {
    "organisations": 10, "users": 254, "permissions": 14, "roles": 40, "role_permissions": 290,
    "memberships": 276, "customers": 1230, "projects": 2300, "work_order_counters": 10,
    "work_orders": 7700, "tasks": 30_800, "comments": 9240, "attachments": 616,
    "tokens": 0, "reports": 0, "notifications": 50_454, "notification_events": 50_454,
    "activity_records": 154_000,
}


def wb(*args, **kwargs):
    return subprocess.run([*CLI, *map(str, args)], cwd=ROOT, capture_output=True, text=True, **kwargs)


@pytest.fixture(scope="module")
def bundle(tmp_path_factory):
    output = tmp_path_factory.mktemp("dataset") / "small"
    result = wb("dataset", "generate", "--output", output)
    assert result.returncode == 0, result.stderr
    return output, json.loads((output / "manifest.json").read_text())


def assert_matches_published_manifest(manifest, revision):
    directory = ROOT / f"datasets/small/v{revision}"
    record = json.loads((directory / "record.json").read_text())
    published_bytes = gzip.decompress((directory / record["manifestFile"]).read_bytes())
    assert sha256(published_bytes).hexdigest() == record["manifestSha256"]

    # Generation binds the current contract and Python lock while published
    # revisions retain their original pins. Every table and object must match.
    published = json.loads(published_bytes)
    assert manifest["inputs"]["contractSha256"] == contract_digest(ROOT)
    assert manifest["inputs"]["toolchain"]["uv.lock"] == digest_file(ROOT / "platform/uv.lock")
    published["inputs"]["contractSha256"] = manifest["inputs"]["contractSha256"]
    published["inputs"]["toolchain"]["uv.lock"] = manifest["inputs"]["toolchain"]["uv.lock"]
    assert manifest == published


def test_independent_generation_and_fixture_contract(bundle, tmp_path):
    first, manifest = bundle
    second = tmp_path / "independent"
    result = wb("dataset", "generate", "--scale", "small", "--output", second)
    assert result.returncode == 0, result.stderr
    assert (first / "manifest.json").read_bytes() == (second / "manifest.json").read_bytes()
    assert manifest["revision"] == 2
    assert_matches_published_manifest(manifest, 2)
    assert official_dataset(ROOT, "small", 2)["manifestSha256"] == digest_file(first / "manifest.json")
    assert {name: table["count"] for name, table in manifest["tables"].items()} == EXPECTED_COUNTS
    for name, metadata in manifest["tables"].items():
        relative = Path("tables") / f"{name}.copy"
        assert digest_file(first / relative) == digest_file(second / relative) == metadata["sha256"]

    bands = Counter(item["sizeBytes"] for item in manifest["objects"])
    assert bands == dict(zip(ATTACHMENT_BANDS, (431, 148, 31, 6), strict=True))
    for item in manifest["objects"]:
        relative = Path("objects") / item["key"]
        assert (second / relative).stat().st_size == item["sizeBytes"]
        assert digest_file(first / relative) == digest_file(second / relative) == item["sha256"]

    probe = manifest["coldStartProbe"]
    schema = YAML(typ="safe").load((ROOT / "contract/openapi.yaml").read_text())
    Draft202012Validator({
        "components": schema["components"], "$ref": "#/components/schemas/WorkOrder",
    }).validate(probe["expectedResponse"])
    assert "accessToken" not in probe
    assert probe["expectedResponse"]["id"] == probe["workOrderId"]
    assert probe["login"]["membershipId"] in {
        row["assignee"]["id"] for row in probe["expectedResponse"]["taskPreview"] if row["assignee"]
    }
    for org in manifest["organisations"]:
        assert set(org["roleLogins"]) == {"Administrator", "Manager", "Technician", "Viewer"}
        assert org["visibility"]["login"] == org["roleLogins"]["Technician"]
        assert org["visibility"]["visibleWorkOrderId"] != org["visibility"]["hiddenWorkOrderId"]

    users = [line.split("\t") for line in (first / "tables/users.copy").read_text().splitlines()]
    assert len({row[3][:29] for row in users}) == len(users)
    for row in users:
        assert row[2] == email(int(row[0]))
        assert re.fullmatch(r"\$2b\$12\$[./A-Za-z0-9]{53}", row[3])
    for row in (users[0], users[-1]):
        assert bcrypt.checkpw(password(int(row[0])).encode(), row[3].encode())


def test_revision_one_matches_published_manifest(tmp_path):
    output = tmp_path / "revision-one"
    result = wb("dataset", "generate", "--revision", 1, "--output", output)
    assert result.returncode == 0, result.stderr
    assert_matches_published_manifest(json.loads((output / "manifest.json").read_text()), 1)


def test_revision_two_supplies_independent_workload_stock(bundle):
    directory, manifest = bundle
    catalog = Catalog(directory, manifest)
    for overload in (False, True):
        attempt = phases(200, overload=overload)
        planner = Planner(catalog, seed=72)
        planner.plan(attempt)
        for phase in attempt:
            assert sum(1 for _ in planner.slots(phase)) == phase.count


@contextmanager
def fresh_rustfs():
    pins = tomllib.loads((ROOT / "platform/services.lock.toml").read_text())
    image = image_reference(pins["rustfs"])
    name = f"wb-dataset-{uuid4().hex}"
    access_key, secret_key = secrets.token_hex(16), secrets.token_hex(24)
    try:
        docker(
            "run", "--detach", "--name", name, "--platform", "linux/amd64",
            "--publish", "127.0.0.1::9000", "--tmpfs", "/data:uid=10001,gid=10001,mode=0770",
            "--env", "RUSTFS_ADDRESS=0.0.0.0:9000", "--env", "RUSTFS_CONSOLE_ENABLE=false",
            "--env", "RUSTFS_OBS_LOG_DIRECTORY=/tmp/logs",
            "--env", f"RUSTFS_ACCESS_KEY={access_key}", "--env", f"RUSTFS_SECRET_KEY={secret_key}",
            image,
        )
        address = docker("port", name, "9000/tcp").strip()
        store = S3(f"http://{address}", "us-east-1", "wb-dataset-test", access_key, secret_key)
        deadline = time.monotonic() + 30
        while store.status("GET", "/") != 200:
            if time.monotonic() >= deadline:
                pytest.fail(f"RustFS did not become ready:\n{docker('logs', name)}")
            time.sleep(0.2)
        assert store.status("PUT", f"/{store.bucket}") == 200
        yield store
    finally:
        try:
            docker("rm", "--force", "--volumes", name)
        except PostgreSQLError:
            if name in docker("ps", "-a", "--format", "{{.Names}}").splitlines():
                raise


def test_postgresql_and_rustfs_load_verification_and_corruption(bundle, tmp_path, monkeypatch):
    output, manifest = bundle
    with fresh_postgresql(ROOT) as database, fresh_rustfs() as store:
        apply_migrations(ROOT, database, "wb_dataset_runtime")
        load(output, manifest, database, store)
        monkeypatch.setenv("WB_S3_ENDPOINT", store.endpoint)
        monkeypatch.setenv("WB_S3_BUCKET", store.bucket)
        monkeypatch.setenv("WB_S3_ACCESS_KEY_ID", store.access_key)
        monkeypatch.setenv("WB_S3_SECRET_ACCESS_KEY", store.secret_key)

        def verify_result(expected=None):
            result = wb("dataset", "verify", "--manifest", output / "manifest.json",
                        "--container", database.container)
            if expected is None:
                assert result.returncode == 0, result.stderr
            else:
                assert result.returncode == 1 and expected in result.stderr, result.stderr

        verify_result()
        first = manifest["objects"][0]
        with pytest.raises(HTTPError) as private:
            LOCAL_HTTP.open(f"{store.endpoint}/{store.bucket}/{first['key']}", timeout=5)
        assert private.value.code == 403
        private.value.close()

        # Two different membership roles use the largest organisation's shared user.
        assert database.query("""
            SELECT m.organisation_id, r.name FROM memberships m JOIN roles r ON r.id = m.role_id
            JOIN users u ON u.id = m.user_id WHERE u.email = :'email' ORDER BY m.organisation_id;
        """, "--set", f"email={manifest['organisations'][0]['roleLogins']['Technician']['email']}") == (
            "1|Technician\n10|Viewer\n"
        )
        assert database.query("""
            SELECT state || ':' || count(*) FROM work_orders WHERE organisation_id=1
            GROUP BY state ORDER BY state;
        """).splitlines() == ["approved:32", "cancelled:20", "closed:220", "completed:28", "draft:28", "in_progress:72"]
        assert database.query("""
            SELECT count(DISTINCT extract(year FROM closed_at)) FROM work_orders WHERE organisation_id=1;
        """).strip() == "3"
        assert database.query("""
            SELECT count(*) FROM work_orders w JOIN organisations o ON o.id=w.organisation_id
            WHERE o.id=10 AND w.state IN ('draft','approved','in_progress')
                AND w.due_date = ('2026-01-01T12:00:00Z'::timestamptz AT TIME ZONE o.time_zone)::date;
        """).strip() == "99"
        assert database.query("""
            SELECT count(*) FROM (SELECT work_order_id FROM tasks GROUP BY work_order_id HAVING count(*) = 7) s;
        """).strip() == "385"

        original_name = database.query("SELECT name FROM organisations WHERE id = 1;").strip()
        database.execute("UPDATE organisations SET name = 'corrupted' WHERE id = 1;")
        verify_result("organisations: loaded row count or SHA-256 differs")
        database.execute("UPDATE organisations SET name = :'original' WHERE id = 1;", "--set", f"original={original_name}")
        database.execute("UPDATE work_order_counters SET last_number = last_number + 1 WHERE organisation_id = 1;")
        verify_result("work_order_counters: loaded row count or SHA-256 differs")
        database.execute("UPDATE work_order_counters SET last_number = last_number - 1 WHERE organisation_id = 1;")
        database.execute("ALTER SEQUENCE public.work_orders_id_seq RESTART WITH 1;")
        verify_result("work_orders: identity sequence should issue 7701 next")
        database.execute("ALTER SEQUENCE public.work_orders_id_seq RESTART WITH 7701;")
        corrupted = tmp_path / "object"
        corrupted.write_bytes(b"x" * first["sizeBytes"])
        store.put({**first, "sha256": sha256(corrupted.read_bytes()).hexdigest()}, corrupted)
        verify_result(f"{first['key']}: object size, SHA-256 or media type differs")
        store.put(first, output / "objects" / first["key"])
        verify_result()

        result = wb("dataset", "probe-token", "--manifest", output / "manifest.json",
                    "--container", database.container)
        assert result.returncode == 0, result.stderr
        bearer = result.stdout.strip()
        assert re.fullmatch(r"[A-Za-z0-9_-]{43}", bearer)
        assert database.query("""
            SELECT user_id, digest, extract(epoch FROM expires_at - issued_at)::integer, expires_at > now()
            FROM tokens;
        """).strip() == f"{manifest['coldStartProbe']['login']['userId']}|{sha256(bearer.encode()).hexdigest()}|86400|t"

        broken_rows = tmp_path / "tables"
        broken_rows.mkdir()
        for path in (output / "tables").iterdir():
            (broken_rows / path.name).symlink_to(path)
        (broken_rows / "organisations.copy").unlink()
        (broken_rows / "organisations.copy").write_text("invalid\n")
        with pytest.raises(DatasetError, match="organisations: COPY file SHA-256 differs"):
            load(tmp_path, manifest, database, store)
