from pathlib import Path
import runpy

import pytest

ROOT = Path(__file__).resolve().parents[2]
SELECTOR = ROOT / ".github/scripts/affected_entries.py"


@pytest.mark.parametrize(("paths", "core_only", "core", "faults", "mutants_only"), [
    ([], False, None, None, False),
    ([], True, None, 0, False),
    (["implementations/go/internal/api/dashboard.go"], False, 1, 0, False),
    (["implementations/django/directory/models.py"], False, 1, 1, False),
    (["implementations/go/internal/jobs/queue.go", "implementations/gin/internal/api/dashboard.go"],
     False, 2, 1, False),
    (["platform/tests/test_results.py"], False, None, 0, False),
    (["contract/coverage.yaml"], False, None, None, False),
    (["compliance/job_fixtures.py"], False, None, None, False),
    (["docs/runbook.md"], False, 0, 0, True),
    (["reviews/go/net-http/REVIEW.md"], False, 0, 0, True),
])
def test_ci_selection(monkeypatch, paths, core_only, core, faults, mutants_only):
    monkeypatch.chdir(ROOT)
    matrices = runpy.run_path(str(SELECTOR))["matrices"]
    result = matrices(paths, None, core_only=core_only)
    smoke = result["smoke"]
    roster = len(list(ROOT.glob("implementations/*/entries/*/entry.yaml")))
    core = roster if core is None else core
    faults = roster if faults is None else faults
    assert [item["shard"] for item in smoke].count("core") == core
    assert [item["shard"] for item in smoke].count("recovery") == faults
    assert [item["shard"] for item in smoke].count("attempt-limits") == faults
    [mutant] = [item for item in smoke if item["mutants"]]
    assert mutant["shard"] == ("mutants" if mutants_only else "core")
    assert {item["id"] for item in result["entries"]} == {item["id"] for item in smoke}
