"""Safe live telemetry projection tests; no AWS, database, or model access."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

from editorial_brain import review_handler


class FakeTable:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def update_item(self, **kwargs):
        self.calls.append(kwargs)
        return {}


def _install_boto(monkeypatch, table: FakeTable) -> None:
    resource = SimpleNamespace(Table=lambda _name: table)
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(resource=lambda _service: resource))
    monkeypatch.setenv("PRODUCER_JOB_TABLE", "jobs")


def _job() -> dict[str, str]:
    return {"scenario_key": "scenario#version", "job_id": "job-id"}


def test_model_call_update_contains_only_safe_aggregates(monkeypatch):
    table = FakeTable()
    _install_boto(monkeypatch, table)
    record = {
        "action": "claim_extraction",
        "model": "safe-model-id",
        "input_tokens": 12,
        "output_tokens": 4,
        "latency_ms": 1234.6,
        "retry_count": 2,
        "reasoning_mode": "standard",
        "prompt": "PRIVATE PROMPT",
        "response": "PRIVATE RESPONSE",
        "thinking": "PRIVATE THINKING",
    }

    review_handler._record_demo_model_call(_job(), record)

    call = table.calls[0]
    encoded = json.dumps(call)
    assert "PRIVATE" not in encoded
    assert ":input" in call["ExpressionAttributeValues"]
    assert call["ExpressionAttributeValues"][":latency"] == 1235
    assert call["ExpressionAttributeValues"][":retries"] == 2
    assert "ADD model_calls" in call["UpdateExpression"]
    assert call["ConditionExpression"] == "job_id = :job_id"


def test_progress_update_advances_to_next_incomplete_check(monkeypatch):
    table = FakeTable()
    _install_boto(monkeypatch, table)

    review_handler._record_demo_progress(
        _job(),
        {
            "check": "C1",
            "cursor": 4,
            "total": 4,
            "checks_state": {
                "C1": {"status": "complete", "cursor": 4},
                "C2": {"status": "pending", "cursor": 0},
                "C4": {"status": "pending", "cursor": 0},
            },
        },
    )

    values = table.calls[0]["ExpressionAttributeValues"]
    assert values[":stage"] == "contradiction"
    assert values[":completed"] == ["input", "parse", "continuity"]
    assert values[":cursor"] == 0
    assert values[":total"] == 0
    assert values[":history"][0]["key"] == "continuity"
    assert values[":history"][0]["status"] == "complete"
    assert "stage_history = list_append" in table.calls[0]["UpdateExpression"]


def test_progress_update_reports_current_check_units(monkeypatch):
    table = FakeTable()
    _install_boto(monkeypatch, table)

    review_handler._record_demo_progress(
        _job(),
        {
            "check": "C2",
            "cursor": 3,
            "total": 9,
            "checks_state": {
                "C1": {"status": "complete", "cursor": 4},
                "C2": {"status": "running", "cursor": 3},
                "C4": {"status": "pending", "cursor": 0},
            },
        },
    )

    values = table.calls[0]["ExpressionAttributeValues"]
    assert values[":stage"] == "contradiction"
    assert values[":cursor"] == 3
    assert values[":total"] == 9
    assert ":history" not in values
    assert "stage_history" not in table.calls[0]["UpdateExpression"]
