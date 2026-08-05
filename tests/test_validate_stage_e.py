"""Stage E live-validation helper tests; no AWS or network calls."""

import subprocess
import sys
from pathlib import Path

from scripts import validate_stage_e
from scripts.validate_stage_e import _running_stage
from editorial_brain.producer_demo import SCENARIO_ID

ROOT = Path(__file__).resolve().parents[1]


def test_running_stage_reports_only_sanitized_stage_key():
    assert _running_stage(
        {"state": "running", "stages": [{"key": "continuity", "status": "running"}]}
    ) == "continuity"
    assert _running_stage({"state": "complete", "stages": []}) == "complete"


def test_transient_retry_handles_gateway_or_concurrency_collision(monkeypatch):
    responses = iter([(503, {}), (200, {"data": {"created": False}})])
    sleeps: list[float] = []
    monkeypatch.setattr(validate_stage_e, "request_json", lambda *args, **kwargs: next(responses))
    monkeypatch.setattr(validate_stage_e.time, "sleep", sleeps.append)

    status, payload = validate_stage_e.request_with_transient_retry(
        "https://example.invalid/api/demo/reviews",
        token="not-a-real-token",
        method="POST",
        body={"scenario_id": SCENARIO_ID},
    )

    assert status == 200
    assert payload["data"]["created"] is False
    assert sleeps == [1.0]


def test_inspect_only_flag_is_available_without_starting_a_review(monkeypatch):
    monkeypatch.setattr("sys.argv", ["validate_stage_e.py", "--inspect-only"])

    assert validate_stage_e.parse_args().inspect_only is True


def test_validator_direct_entrypoint_can_load_the_shared_scenario_contract():
    result = subprocess.run(
        [sys.executable, "scripts/validate_stage_e.py", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "--inspect-only" in result.stdout
