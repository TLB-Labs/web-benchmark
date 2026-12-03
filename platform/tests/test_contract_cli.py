from hashlib import sha256
import json
from pathlib import Path
from shutil import copy2, copytree
import subprocess
import sys

import pytest
from ruamel.yaml import YAML


ROOT = Path(__file__).resolve().parents[2]
WB = Path(sys.executable).with_name("wb")


def contract(cwd: Path, *arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [WB, "contract", *arguments], cwd=cwd, text=True, capture_output=True, timeout=15
    )


@pytest.fixture
def checkout(tmp_path):
    copytree(ROOT / "contract", tmp_path / "contract")
    (tmp_path / "platform").mkdir()
    copy2(ROOT / "platform/toolchain.lock.toml", tmp_path / "platform")
    return tmp_path


def test_pin_describes_the_checked_in_file():
    result = contract(ROOT, "pin")

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "version": openapi_version(ROOT / "contract/openapi.yaml"),
        "sha256": expected_digest(ROOT),
    }


def openapi_version(path):
    return YAML(typ="safe").load(path.read_text(encoding="utf-8"))["info"]["version"]


def expected_digest(root):
    files = ["contract/behaviour.md", "contract/openapi.yaml", "contract/time-zones.txt"]
    files += [f"contract/nginx-problems/{name}" for name in ("400.json", "413.json", "502.json", "504.json")]
    listing = "".join(f"{sha256((root / name).read_bytes()).hexdigest()}  {name}\n" for name in sorted(files))
    return sha256(listing.encode()).hexdigest()


def test_pin_changes_when_behavioural_rules_change(tmp_path, checkout):
    before = json.loads(contract(ROOT, "pin", "--root", str(checkout)).stdout)["sha256"]
    rules = checkout / "contract/behaviour.md"
    rules.write_bytes(rules.read_bytes() + b"\n")

    after = json.loads(contract(ROOT, "pin", "--root", str(checkout)).stdout)["sha256"]

    assert before != after
    assert after == expected_digest(checkout)


def test_pin_hashes_original_bytes_and_reads_version_from_explicit_root(tmp_path, checkout):
    document = checkout / "contract/openapi.yaml"
    version = "9.8.7"
    original = f"version: {openapi_version(document)}".encode()
    raw = document.read_bytes().replace(original, f"version: {version}".encode(), 1).replace(b"\n", b"\r\n")
    document.write_bytes(raw)

    result = contract(tmp_path.parent, "pin", "--root", str(checkout))

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"version": version, "sha256": expected_digest(checkout)}


def test_validates_the_full_contract():
    result = contract(ROOT, "validate")

    assert result.returncode == 0, result.stderr
    assert "coverage for 50 business operations" in result.stdout


def test_missing_operation_in_coverage_map_fails(checkout):
    coverage = checkout / "contract/coverage.yaml"
    content = coverage.read_text(encoding="utf-8")
    coverage.write_text(content[:content.index("getDashboard:")], encoding="utf-8")

    result = contract(checkout, "validate")

    assert result.returncode == 1
    assert "contract/coverage.yaml: missing operation getDashboard" in result.stderr


def test_missing_applicable_isolation_fails(checkout):
    coverage = checkout / "contract/coverage.yaml"
    content = coverage.read_text(encoding="utf-8")
    coverage.write_text(content.replace("isolation: [bearer, current user only]", "isolation: []"), encoding="utf-8")

    result = contract(checkout, "validate")

    assert result.returncode == 1
    assert "getMe.isolation needs bearer coverage" in result.stderr


def test_time_zone_inventory_must_match_pinned_release(checkout):
    inventory = checkout / "contract/time-zones.txt"
    zones = set(inventory.read_text(encoding="ascii").splitlines())
    assert "UTC" in zones
    assert "Factory" not in zones
    zones.add("Factory")
    inventory.write_bytes(("\n".join(sorted(zones)) + "\n").encode("ascii"))

    result = contract(checkout, "validate")

    assert result.returncode == 1
    assert "contract/time-zones.txt: inventory must match pinned IANA release 2026f" in result.stderr


@pytest.mark.parametrize(
    ("reference", "diagnosis"),
    [
        ("#/components/schemas/Missing", "unresolved reference"),
        ("https://example.test/contract.yaml", "expected a same-document JSON Pointer"),
    ],
)
def test_checks_even_unused_references_offline(checkout, reference, diagnosis):
    document = checkout / "contract/openapi.yaml"
    with document.open("a", encoding="utf-8") as handle:
        handle.write(f"x-unused:\n  $ref: '{reference}'\n")

    result = contract(checkout, "validate")

    assert result.returncode == 1
    assert f"contract/openapi.yaml#/x-unused: {diagnosis}" in result.stderr


def test_checks_static_nginx_problem_against_its_response_schema(checkout):
    problem = checkout / "contract/nginx-problems/413.json"
    body = json.loads(problem.read_bytes())
    body["status"] = 422
    problem.write_text(json.dumps(body), encoding="utf-8")

    result = contract(checkout, "validate")

    assert result.returncode == 1
    assert "invalid example nginx-problems/413.json" in result.stderr
