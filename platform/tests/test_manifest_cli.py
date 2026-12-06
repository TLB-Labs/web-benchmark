from pathlib import Path
import subprocess
import sys

import pytest


FIXTURES = Path(__file__).parent / "fixtures"
WB = Path(sys.executable).with_name("wb")
ENTRY = Path("implementations/fixture/entries/http/entry.yaml")


def stage(root: Path, path: Path, fixture: str, replacements: dict[str, str] | None = None) -> None:
    manifest = root / path
    manifest.parent.mkdir(parents=True, exist_ok=True)
    content = (FIXTURES / fixture).read_text(encoding="utf-8")
    for old, new in (replacements or {}).items():
        assert old in content
        content = content.replace(old, new)
    manifest.write_text(content, encoding="utf-8")


def validate(cwd: Path, *arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [WB, "manifest", "validate", *arguments], cwd=cwd, text=True, capture_output=True, timeout=15
    )


def test_discovers_entries_without_a_registry(tmp_path):
    stage(tmp_path, ENTRY, "valid-entry.yaml")
    stage(
        tmp_path,
        Path("implementations/fixture/entries/http-dev/entry.yaml"),
        "valid-entry.yaml",
        {
            "id: http\n": "id: http-dev\n",
            "package: fixture\n    version: '1.2.3'\n    origin: https://example.org/fixture-1.2.3.tar.gz": (
                "repository: https://example.org/fixture.git\n"
                "    ref: refs/heads/main\n"
                "    commit: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
            ),
            "channel: stable": "channel: dev",
            "designation: Stable release": "designation: Unreleased source",
        },
    )
    (tmp_path / "entry.yaml").write_text("outside implementations", encoding="utf-8")

    result = validate(tmp_path)

    assert result.returncode == 0, result.stderr
    assert result.stdout == "Validated 2 entry manifest(s).\n"
    assert result.stderr == ""


def test_reports_errors_across_manifests_and_fields(tmp_path):
    stage(tmp_path, ENTRY, "invalid-entry.yaml")
    malformed = Path("implementations/broken/entries/api/entry.yaml")
    stage(tmp_path, malformed, "malformed-entry.yaml")
    duplicate = Path("implementations/fixture/entries/duplicate/entry.yaml")
    stage(tmp_path, duplicate, "duplicate-entry.yaml")
    misplaced = Path("implementations/fixture/stray/entry.yaml")
    stage(tmp_path, misplaced, "invalid-entry.yaml")

    result = validate(tmp_path)

    assert result.returncode == 1
    assert result.stdout == ""
    for diagnosis in (
        f"{ENTRY}: (root): Additional properties are not allowed ('unknownRoot' was unexpected)",
        f"{ENTRY}: /services: Additional properties are not allowed ('unexpectedService' was unexpected)",
        f"{ENTRY}: /manifestVersion: expected 1",
        f"{ENTRY}: /implementation: expected 'fixture' from the manifest path",
        f"{ENTRY}: /id: expected 'http' from the manifest path",
        f"{ENTRY}: /services/redis: expected True",
        f"{ENTRY}: /resources/idiomatic-production/baseline/postgresqlMaxConnections: maximum is 90",
        f"{ENTRY}: /tuning/optimised: expected type 'null'",
        f"{malformed}: line 2, column 1: invalid YAML manifest",
        f"{duplicate}: line 3, column 1: duplicate YAML mapping key",
        f"{misplaced}: expected implementations/<implementation-id>/entries/<entry-id>/entry.yaml",
    ):
        assert diagnosis in result.stderr
    assert "error(s) across 4 manifest(s)." in result.stderr


def test_checks_references_even_when_a_schema_field_is_invalid(tmp_path):
    stage(
        tmp_path,
        ENTRY,
        "valid-entry.yaml",
        {
            "image: app\n    argv: [fixture, serve]": "image: absent\n    argv: [fixture, serve]",
            "template: http": "template: fastcgi",
            "workerReplicas: {jobs: 1}": "workerReplicas: {unknown: 1}",
            "role: nginx": "role: private-setting",
        },
    )

    result = validate(tmp_path)

    assert result.returncode == 1
    assert "/processes/nginx/template: must match the web protocol" in result.stderr
    assert "/processes/web/image: expected a declared application image" in result.stderr
    assert "/workerReplicas/jobs: missing settings for declared worker" in result.stderr
    assert "/workerReplicas/unknown: no such worker in processes.workers" in result.stderr
    assert "/images/nginx/role: expected 'nginx'" in result.stderr
    assert "private-setting" not in result.stderr


@pytest.mark.parametrize(
    ("original", "replacement", "diagnosis"),
    [
        ("      origin: https://example.org/runtime-4.5.6.tar.gz", "      origin: relative/path",
         "/runtime/components/fixture-runtime/origin: expected format 'uri'"),
        ("indexOverlay: {version: 2}", "indexOverlay: {version: 1}",
         "/profiles/idiomatic-production/indexOverlay/version: expected 2"),
        ("  status: pending", "  status: passed",
         "/review: 'record' is a required property"),
    ],
)
def test_rejects_invalid_contract_fields(tmp_path, original, replacement, diagnosis):
    stage(tmp_path, ENTRY, "valid-entry.yaml", {original: replacement})

    result = validate(tmp_path)

    assert result.returncode == 1
    assert diagnosis in result.stderr


def test_accepts_empty_implementations_with_an_explicit_root(tmp_path):
    checkout = tmp_path / "checkout"
    (checkout / "implementations").mkdir(parents=True)

    result = validate(tmp_path, "--root", str(checkout))

    assert result.returncode == 0, result.stderr
    assert result.stdout == "Validated 0 entry manifest(s).\n"


def test_missing_implementations_is_an_error(tmp_path):
    result = validate(tmp_path)

    assert result.returncode == 1
    assert result.stderr == "implementations: expected a directory under the repository root\n"
