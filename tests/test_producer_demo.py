"""Immutable producer-demo contract tests; no AWS, model, or database access."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from editorial_brain.producer_demo import (
    MAX_REQUEST_BYTES,
    SCENARIO_ID,
    ProducerDemoApi,
    create_fixture_workflow,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "sample-corpus" / "demo" / "review-runs.json"
DRAFT = ROOT / "sample-corpus" / "drafts" / "1011-draft.md"
EPISODES = sorted((ROOT / "sample-corpus" / "episodes").glob("*.md"))
PREVIOUS_RUN_ID = "11111111-1111-4111-8111-111111111111"
RUN_ID = "22222222-2222-4222-8222-222222222222"


class Clock:
    def __init__(self) -> None:
        self.monotonic = 100.0
        self.wall = 1_785_654_000.0

    def monotonic_now(self) -> float:
        return self.monotonic

    def wall_now(self) -> float:
        return self.wall


def _api(clock: Clock | None = None) -> tuple[ProducerDemoApi, Clock]:
    clock = clock or Clock()
    workflow = create_fixture_workflow(
        draft_path=DRAFT,
        report_fixture_path=FIXTURE,
        episode_paths=EPISODES,
        monotonic=clock.monotonic_now,
        wall_time=clock.wall_now,
    )
    return ProducerDemoApi(workflow), clock


def _start(api: ProducerDemoApi, body: bytes | None = None):
    body = body or json.dumps({"scenario_id": SCENARIO_ID}).encode("utf-8")
    return api.handle(
        "POST",
        "/api/demo/reviews",
        body=body,
        content_type="application/json",
        declared_length=len(body),
    )


def test_scenario_is_locked_synthetic_and_contains_no_storage_path():
    api, _ = _api()

    response = api.handle("GET", "/api/demo/scenario")

    assert response.status == 200
    scenario = response.body["data"]["scenario"]
    assert scenario["scenario_id"] == SCENARIO_ID
    assert scenario["editable"] is False
    assert scenario["archive_episode_count"] == 9
    assert scenario["checks"] == ["C1", "C2", "C4"]
    assert len(scenario["fixture_sha256_prefix"]) == 12
    assert "verification has become the expensive part" in scenario["preview"]
    assert "DRAFT SCRIPT WITH DELIBERATELY PLANTED ERRORS" not in scenario["preview"]
    encoded = json.dumps(response.body)
    assert "sample-corpus" not in encoded
    assert "s3://" not in encoded
    assert response.body["data"]["job"] is None


def test_new_fixture_does_not_fabricate_live_provenance_or_model_audit():
    runs = json.loads(FIXTURE.read_text(encoding="utf-8"))["runs"]
    result = next(run for run in runs if run["run_id"] == RUN_ID)

    for finding in result["findings"]:
        for citation in finding["citations"]:
            assert "rank" not in citation
            assert "similarity" not in citation
            assert "adjudication_confidence" not in citation
            assert "segment_id" not in citation
            assert "claim_id" not in citation
        assert "review" not in finding

    assert [event["action"] for event in result["audit"]] == [
        "run_started",
        "run_completed",
    ]
    assert all(event["model"] is None for event in result["audit"])


def test_scenario_get_returns_the_existing_terminal_job_without_replaying_it():
    api, clock = _api()
    started = _start(api).body["data"]["job"]
    clock.monotonic += 10

    data = api.handle("GET", "/api/demo/scenario").body["data"]

    assert data["job"]["job_id"] == started["job_id"]
    assert data["job"]["state"] == "complete"


def test_repeated_and_concurrent_submissions_share_one_canonical_job():
    api, _ = _api()

    with ThreadPoolExecutor(max_workers=8) as executor:
        responses = list(executor.map(lambda _: _start(api), range(24)))

    jobs = [response.body["data"]["job"] for response in responses]
    assert len({job["job_id"] for job in jobs}) == 1
    assert sum(response.body["data"]["created"] for response in responses) == 1
    assert {response.status for response in responses} == {200, 202}


def test_progress_is_ordered_and_fixture_replay_is_explicit():
    api, clock = _api()
    assert api.workflow.visible_run_ids() == (PREVIOUS_RUN_ID,)
    started = _start(api).body["data"]["job"]

    assert started["mode"] == "synthetic_fixture_replay"
    assert started["state"] == "running"
    assert "No AWS, database, or model call" in started["notice"]
    assert "not live execution proof" in started["notice"]
    assert started["stages"][0]["status"] == "running"
    assert all(stage["status"] == "pending" for stage in started["stages"][1:])

    clock.monotonic += 10
    completed = api.handle("GET", f"/api/demo/jobs/{started['job_id']}").body["data"]["job"]

    assert completed["state"] == "complete"
    assert all(stage["status"] == "complete" for stage in completed["stages"])
    assert completed["result_run_id"] == RUN_ID
    assert api.workflow.visible_run_ids() == (RUN_ID, PREVIOUS_RUN_ID)


def test_start_rejects_every_caller_controlled_input_surface():
    api, _ = _api()
    cases = [
        (b"not-json", "application/json", "invalid_json"),
        (b'{"scenario_id":"unknown"}', "application/json", "scenario_not_found"),
        (json.dumps({"scenario_id": SCENARIO_ID, "script": "attack"}).encode(), "application/json", "invalid_request"),
        (
            f'{{"scenario_id":"{SCENARIO_ID}","scenario_id":"{SCENARIO_ID}"}}'.encode(),
            "application/json",
            "invalid_json",
        ),
        (json.dumps({"scenario_id": SCENARIO_ID}).encode(), "text/plain", "unsupported_media_type"),
        (b"x" * (MAX_REQUEST_BYTES + 1), "application/json", "request_too_large"),
    ]

    for body, content_type, expected_code in cases:
        response = api.handle(
            "POST",
            "/api/demo/reviews",
            body=body,
            content_type=content_type,
            declared_length=len(body),
        )
        assert response.body["error"]["code"] == expected_code

    assert api.workflow.is_started() is False


def test_unknown_job_and_wrong_methods_fail_closed():
    api, _ = _api()

    missing = api.handle("GET", "/api/demo/jobs/33333333-3333-4333-8333-333333333333")
    malformed = api.handle("GET", "/api/demo/jobs/not-a-uuid")
    scenario_write = api.handle("POST", "/api/demo/scenario")

    assert missing.status == 404
    assert malformed.status == 400
    assert scenario_write.status == 405
    assert scenario_write.headers["Allow"] == "GET, OPTIONS"
