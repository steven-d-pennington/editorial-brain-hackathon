"""Stage E adapter contract tests; no AWS, database, or model access."""

from __future__ import annotations

import json
from pathlib import Path

from editorial_brain import producer_api_handler as handler
from editorial_brain.producer_demo import SCENARIO_ID, live_job_projection

ROOT = Path(__file__).resolve().parents[1]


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


def _stage_f_env(monkeypatch) -> None:
    _env(monkeypatch)
    monkeypatch.setenv("STAGE_F_ENABLED", "true")
    monkeypatch.setenv("CAMPAIGN_MAX_EXECUTIONS", "30")
    monkeypatch.setenv(
        "STAGE_F_MANIFEST_PATH",
        str(ROOT / "sample-corpus" / "demo" / "stage-f-scenarios.json"),
    )
    monkeypatch.setenv("STAGE_F_DRAFT_DIR", str(ROOT / "sample-corpus" / "drafts"))
    handler._REGISTRY_CACHE = None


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
    assert running["stage_history"] == [
        {
            "key": "input",
            "label": "Sample input verified",
            "status": "complete",
            "completed_at": None,
            "timing": "completion_state_only",
        },
        {
            "key": "parse",
            "label": "Draft parsed",
            "status": "complete",
            "completed_at": None,
            "timing": "completion_state_only",
        },
        {
            "key": "continuity",
            "label": "Continuity retrieval",
            "status": "complete",
            "completed_at": None,
            "timing": "completion_state_only",
        },
    ]


def test_live_projection_sanitizes_recorded_stage_completion_receipts():
    projection = live_job_projection(
        {
            "job_id": handler._JOB_ID,
            "state": "running",
            "current_stage": "contradiction",
            "completed_stages": ["input", "parse", "continuity"],
            "created_at": "2026-08-02T12:00:00Z",
            "stage_history": [
                {
                    "key": "continuity",
                    "status": "complete",
                    "completed_at": "2026-08-02T12:01:02Z",
                    "prompt": "PRIVATE",
                },
                {"key": "unknown", "status": "complete", "completed_at": "PRIVATE"},
            ],
        }
    )

    continuity = next(item for item in projection["stage_history"] if item["key"] == "continuity")
    assert continuity == {
        "key": "continuity",
        "label": "Continuity retrieval",
        "status": "complete",
        "completed_at": "2026-08-02T12:01:02Z",
        "timing": "recorded_transition",
    }
    assert "PRIVATE" not in json.dumps(projection)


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


def test_stage_f_scenario_issues_or_reuses_opaque_visitor_and_complete_synthetic_script(monkeypatch):
    _stage_f_env(monkeypatch)
    token = "visitor01xxxxxxxxxxxxxxx"
    monkeypatch.setattr(handler, "_get_visitor_job", lambda value: None)
    monkeypatch.setattr(
        handler,
        "_campaign_projection",
        lambda: {
            "accepted_executions": 2,
            "maximum_executions": 30,
            "remaining_executions": 28,
            "exhausted": False,
        },
    )
    event = _event("GET", "/api/demo/scenario")
    event["headers"] = {"x-demo-visitor": token}

    response = handler.lambda_handler(event)
    data = json.loads(response["body"])["data"]

    assert response["statusCode"] == 200
    assert data["visitor_token"] == token
    assert data["scenario"]["scenario_id"].startswith("planted-review-")
    assert data["scenario"]["script"].startswith("## Cold open")
    assert data["scenario"]["editable"] is False
    assert data["campaign"]["remaining_executions"] == 28
    encoded = json.dumps(data)
    assert "draft_key" not in encoded
    assert "sample-corpus" not in encoded
    assert "s3://" not in encoded


def test_stage_f_start_passes_only_assigned_scenario_and_private_nickname_to_atomic_gate(monkeypatch):
    _stage_f_env(monkeypatch)
    monkeypatch.setenv("STAGE_E_ENABLED", "false")
    token = "visitor02xxxxxxxxxxxxxxx"
    scenario = handler._assigned_scenario(token)
    captured = {}

    def create(visitor_token, assigned, nickname):
        captured.update(token=visitor_token, scenario=assigned, nickname=nickname)
        return (
            {
                "job_id": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
                "scenario_id": assigned["scenario_id"],
                "scenario_version": assigned["scenario_version"],
                "state": "queued",
                "current_stage": "input",
                "completed_stages": [],
                "created_at": "2026-08-12T12:00:00Z",
            },
            True,
        )

    monkeypatch.setattr(handler, "_create_or_get_campaign_job", create)
    monkeypatch.setattr(
        handler,
        "_campaign_projection",
        lambda: {"accepted_executions": 1, "maximum_executions": 30, "remaining_executions": 29, "exhausted": False},
    )
    event = _event(
        "POST",
        "/api/demo/reviews",
        {"scenario_id": scenario["scenario_id"], "nickname": "Private Judge"},
    )
    event["headers"]["x-demo-visitor"] = token

    response = handler.lambda_handler(event)

    assert response["statusCode"] == 202
    assert captured == {"token": token, "scenario": scenario, "nickname": "Private Judge"}
    assert "Private Judge" not in response["body"]
    assert token not in response["body"]


def test_stage_f_is_an_independent_launcher_and_stream_enable_switch(monkeypatch):
    _stage_f_env(monkeypatch)
    monkeypatch.setenv("STAGE_E_ENABLED", "false")

    assert handler._stage_f_enabled() is True
    assert handler._launcher_enabled() is True

    monkeypatch.setenv("STAGE_F_ENABLED", "false")
    assert handler._launcher_enabled() is False


def test_stage_f_atomic_gate_reserves_control_visitor_and_job_in_one_transaction(monkeypatch):
    _stage_f_env(monkeypatch)
    token = "visitor03xxxxxxxxxxxxxxx"
    scenario = handler._assigned_scenario(token)
    captured = {}

    class Client:
        def transact_write_items(self, **kwargs):
            captured.update(kwargs)
            return {}

    import boto3

    monkeypatch.setattr(handler, "_get_visitor_job", lambda value: None)
    monkeypatch.setattr(boto3, "client", lambda service: Client())

    item, created = handler._create_or_get_campaign_job(token, scenario, "Private Judge")

    assert created is True
    assert item["record_type"] == "job"
    assert len(captured["TransactItems"]) == 3
    update = captured["TransactItems"][0]["Update"]
    assert "accepted_executions < :max" in update["ConditionExpression"]
    assert "ADD accepted_executions :one" in update["UpdateExpression"]
    encoded = json.dumps(captured)
    assert token not in encoded
    assert "Private Judge" in encoded
