from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "contract/nginx-problems"
RUNTIME = ROOT / "platform/src/wb/runtime/nginx/problems"


def test_runtime_serves_the_contract_nginx_problem_bodies():
    contract = {path.name: path.read_bytes() for path in CONTRACT.glob("*.json")}
    runtime = {path.name: path.read_bytes() for path in RUNTIME.glob("*.json")}

    assert set(contract) == {"400.json", "413.json", "502.json", "504.json"}
    assert runtime == contract
