"""Stage E adapter contract tests; no AWS, database, or model access."""

from __future__ import annotations

import json

from editorial_brain import producer_api_handler as handler
from editorial_brain.producer_demo import SCENARIO_ID, live_job_projection


def _event(method: str, path: str, body: dict | None = None) -> dict:
    event = {
        "rawPath": path,
        "requestContext": {"http": {"method": method}},
        "headers": {},
    }
    if body is not None:
        encoded = json.dumps(body)
        event["body"] = encoded
        event["headers"] = {
            "content-type": "application/json",
            "content-length": str(len(encoded)),
        }
    return event


def _env(monkeypatch, *, enabled: bool = True) -> None:
    monkeypatch.setenv("STAGE_E_ENABLED", str(enabled).lower())
    monkeypatch.setenv("PINNED_DRAFT_SHA256", "a" * 64)
    monkeypatch.setenv("PRODUCER_JOB_TABLE", "jobs")
    monkeypatch.setenv("JOB_RETENTION_DAYS", "60")


def test_scenario_response_is_sanitized_and_contains_only_digest_prefix(monkeypatch):
    _env(monkeypatch)
    monkeypatch.setattr(handler, "_get_job", lambda: None)
    response = handler.lambda_handler(_event("GET", "/api/demo/scenario"))
    data = json.loads(response["body"])["data"]
    payload = data["scenario"]

    assert response["statusCode"] == 200
    assert payload["scenario_id"] == SCENARIO_ID
    assert payload["fixture_sha256_prefix"] == "a" * 12
    assert "script_key" not in json.dumps(payload)
    assert "s3://" not in json.dumps(payload)
    assert data["job"] is None


def test_scenario_returns_existing_canonical_job_without_starting_another(monkeypatch):
    _env(monkeypatch)
    monkeypatch.setattr(
        handler,
        "_get_job",
        lambda: {
            "job_id": handler._JOB_ID,
            "state": "complete",
            "created_at": "2026-08-02T12:00:00Z",
            "completed_stages": ["input", "parse", "continuity", "contradiction", "style", "report"],
            "current_stage": "report",
            "result_run_id": "11111111-1111-4111-8111-111111111111",
        },
    )

    data = json.loads(handler.lambda_handler(_event("GET", "/api/demo/scenario"))["body"])[
        "data"
    ]

    assert data["job"]["state"] == "complete"
    assert data["job"]["result_run_id"] == "11111111-1111-4111-8111-111111111111"


def test_disabled_launcher_fails_before_creating_a_job(monkeypatch):
    _env(monkeypatch, enabled=False)
    monkeypatch.setattr(
        handler,
        "_create_or_get_job",
        lambda: (_ for _ in ()).throw(AssertionError("disabled launcher created a job")),
    )

    response = handler.lambda_handler(
        _event("POST", "/api/demo/reviews", {"scenario_id": SCENARIO_ID})
    )

    assert response["statusCode"] == 503
    assert json.loads(response["body"])["error"]["code"] == "launcher_disabled"


def test_start_accepts_only_scenario_id_and_returns_canonical_job(monkeypatch):
    _env(monkeypatch)
    item = {
        "job_id": handler._JOB_ID,
        "state": "queued",
        "created_at": "2026-08-02T12:00:00Z",
        "completed_stages": [],
        "current_stage": "input",
    }
    monkeypatch.setattr(handler, "_create_or_get_job", lambda: (item, True))

    accepted = handler.lambda_handler(
        _event("POST", "/api/demo/reviews", {"scenario_id": SCENARIO_ID})
    )
    rejected = handler.lambda_handler(
        _event("POST", "/api/demo/reviews", {"scenario_id": SCENARIO_ID, "script": "x"})
    )

    assert accepted["statusCode"] == 202
    assert json.loads(accepted["body"])["data"]["job"]["mode"] == "live_execution"
    assert rejected["statusCode"] == 400


def test_live_projection_never_invents_progress_or_result():
    running = live_job_projection(
        {
            "job_id": handler._JOB_ID,
            "state": "running",
            "current_stage": "contradiction",
            "completed_stages": ["input", "parse", "continuity"],
            "created_at": "2026-08-02T12:00:00Z",
        }
    )

    assert [stage["status"] for stage in running["stages"]] == [
        "complete",
        "complete",
        "complete",
        "running",
        "pending",
        "pending",
    ]
    assert running["result_run_id"] is None
    assert "raw" not in json.dumps(running).lower()


def test_live_projection_exposes_only_safe_aggregate_telemetry():
    projection = live_job_projection(
        {
            "job_id": handler._JOB_ID,
            "state": "running",
            "current_stage": "contradiction",
            "completed_stages": ["input", "parse", "continuity"],
            "created_at": "2026-08-02T12:00:00Z",
            "updated_at": "2026-08-02T12:01:00Z",
            "unit_cursor": 3,
            "unit_total": 9,
            "model_id": "us.anthropic.claude-haiku-4-5-v1:0",
            "model_calls": 12,
            "input_tokens": 4200,
            "output_tokens": 850,
            "provider_latency_ms": 32100,
            "recovered_retries": 2,
            "reasoning_mode": "standard",
            "prompt": "PRIVATE PROMPT",
            "thinking": "PRIVATE REASONING",
            "response": "PRIVATE RESPONSE",
        }
    )

    telemetry = projection["telemetry"]
    assert telemetry == {
        "active_check": "contradiction",
        "unit_cursor": 3,
        "unit_total": 9,
        "model": "us.anthropic.claude-haiku-4-5-v1:0",
        "model_calls": 12,
        "input_tokens": 4200,
        "output_tokens": 850,
        "provider_latency_ms": 32100,
        "recovered_retries": 2,
        "reasoning_mode": "standard",
        "last_updated_at": "2026-08-02T12:01:00Z",
    }
    encoded = json.dumps(projection)
    assert "PRIVATE" not in encoded
    assert "prompt" not in encoded.lower()
    assert "thinking" not in encoded.lower()
