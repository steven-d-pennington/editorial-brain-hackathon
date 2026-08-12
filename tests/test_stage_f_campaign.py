"""Stage F campaign, privacy, quota, and registry tests; local-only with no cloud calls."""

from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from editorial_brain.producer_demo import (
    MAX_CAMPAIGN_EXECUTIONS,
    ProducerDemoApi,
    create_campaign_workflow,
)
from editorial_brain.chunking import build_segments
from editorial_brain.script_parser import parse_script
from scripts.stage_f_registry import upload_registry

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "sample-corpus" / "demo" / "stage-f-scenarios.json"
FIXTURE = ROOT / "sample-corpus" / "demo" / "stage-f-review-runs.json"
EPISODES = sorted((ROOT / "sample-corpus" / "episodes").glob("*.md"))


class Clock:
    def __init__(self) -> None:
        self.monotonic = 100.0
        self.wall = 1_786_500_000.0

    def monotonic_now(self) -> float:
        return self.monotonic

    def wall_now(self) -> float:
        return self.wall


def _token(index: int) -> str:
    return f"visitor{index:02d}" + ("x" * 15)


def _api(*, maximum: int = MAX_CAMPAIGN_EXECUTIONS) -> tuple[ProducerDemoApi, Clock]:
    clock = Clock()
    workflow = create_campaign_workflow(
        repo_root=ROOT,
        manifest_path=MANIFEST,
        report_fixture_path=FIXTURE,
        episode_paths=EPISODES,
        max_executions=maximum,
        monotonic=clock.monotonic_now,
        wall_time=clock.wall_now,
    )
    return ProducerDemoApi(workflow), clock


def _session(api: ProducerDemoApi, token: str) -> dict:
    response = api.handle("GET", "/api/demo/scenario", visitor_token=token)
    assert response.status == 200
    return response.body["data"]


def _start(api: ProducerDemoApi, token: str, scenario_id: str, nickname: str | None = None):
    payload = {"scenario_id": scenario_id}
    if nickname is not None:
        payload["nickname"] = nickname
    body = json.dumps(payload).encode("utf-8")
    return api.handle(
        "POST",
        "/api/demo/reviews",
        body=body,
        content_type="application/json",
        declared_length=len(body),
        visitor_token=token,
    )


def test_registry_has_twelve_integrity_checked_distinct_complete_synthetic_scripts():
    api, _ = _api()
    workflow = api.workflow

    assert len(workflow.scenarios) == 12
    assert len({scenario.scenario_id for scenario in workflow.scenarios}) == 12
    assert len({scenario.draft_path for scenario in workflow.scenarios}) == 12
    assert all(scenario.scenario_id.startswith("planted-review-") for scenario in workflow.scenarios)
    for scenario in workflow.scenarios:
        projection = scenario.public_dict()
        assert projection["editable"] is False
        assert len(projection["fixture_sha256_prefix"]) == 12
        assert projection["script"].count("**") >= 8
        assert "DRAFT SCRIPT" not in projection["script"]
        assert "sample-corpus" not in json.dumps(projection)
        assert "s3://" not in json.dumps(projection)


def test_registry_tool_drives_validation_path_listing_and_exact_package(tmp_path):
    tool = ROOT / "scripts" / "stage_f_registry.py"
    verified = subprocess.run(
        [sys.executable, str(tool), "verify"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    listed = subprocess.run(
        [sys.executable, str(tool), "paths"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    target = tmp_path / "stage_f"
    subprocess.run(
        [sys.executable, str(tool), "package", "--target", str(target)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )

    assert "exact 12-file" in verified.stdout
    assert listed == [f"sample-corpus/drafts/{episode}-draft.md" for episode in range(1011, 1023)]
    assert (target / "stage-f-scenarios.json").read_bytes() == MANIFEST.read_bytes()
    assert sorted(path.name for path in (target / "drafts").iterdir()) == [
        f"{episode}-draft.md" for episode in range(1011, 1023)
    ]


def test_registry_upload_uses_exact_paths_without_a_shell(monkeypatch):
    commands = []

    def capture(command, *, check):
        commands.append((command, check))

    monkeypatch.setattr("scripts.stage_f_registry.subprocess.run", capture)
    upload_registry(
        "editorial-brain-synthetic-fixtures",
        profile="editorial-brain",
        region="us-west-2",
    )

    assert len(commands) == 12
    assert all(check is True for _, check in commands)
    assert all(isinstance(command, list) for command, _ in commands)
    assert [command[-2] for command, _ in commands] == [
        f"s3://editorial-brain-synthetic-fixtures/drafts/SAMPLE/{episode}-draft.md"
        for episode in range(1011, 1023)
    ]


def test_stage_f_source_citations_use_exact_public_corpus_titles_turns_and_text():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    archive: dict[int, tuple[str, dict[int, object]]] = {}
    for path in EPISODES:
        parsed = parse_script(path.read_text(encoding="utf-8"), source_key=str(path))
        segments = build_segments(parsed, max_tokens=512, overlap_tokens=64)
        archive[parsed.meta.episode_id] = (parsed.meta.title, {segment.seq: segment for segment in segments})

    assert len(fixture["runs"]) == 13
    for run in fixture["runs"]:
        for finding in run["findings"]:
            for citation in finding["citations"]:
                if "episode_id" not in citation:
                    continue
                title, segments = archive[citation["episode_id"]]
                assert citation["episode_title"] == title
                assert citation["seq"] in segments
                segment = segments[citation["seq"]]
                assert citation["speaker"] == segment.speaker
                exact_excerpt = citation.get("quote") or citation.get("prior_claim")
                assert exact_excerpt
                assert exact_excerpt in segment.content


def test_session_assignment_is_stable_and_exposes_complete_script_and_campaign_counts():
    api, _ = _api()
    first = _session(api, _token(1))
    again = _session(api, _token(1))

    assert first["visitor_token"] == _token(1)
    assert first["scenario"] == again["scenario"]
    assert first["scenario"]["script"].startswith("## Cold open")
    assert first["campaign"] == {
        "accepted_executions": 0,
        "maximum_executions": 30,
        "remaining_executions": 30,
        "exhausted": False,
    }
    assignments = {_session(api, _token(index))["scenario"]["scenario_id"] for index in range(24)}
    assert len(assignments) >= 8


def test_one_visitor_concurrent_retries_create_one_job_and_private_nickname_never_projects():
    api, _ = _api()
    token = _token(2)
    scenario_id = _session(api, token)["scenario"]["scenario_id"]

    with ThreadPoolExecutor(max_workers=8) as executor:
        responses = list(
            executor.map(lambda _: _start(api, token, scenario_id, "Judge Two"), range(24))
        )

    jobs = [response.body["data"]["job"] for response in responses]
    assert len({job["job_id"] for job in jobs}) == 1
    assert sum(response.body["data"]["created"] for response in responses) == 1
    assert api.workflow.campaign_projection()["accepted_executions"] == 1
    assert api.workflow.private_nickname(token) == "Judge Two"
    assert "Judge Two" not in json.dumps([response.body for response in responses])
    assert token not in json.dumps([response.body for response in responses])


def test_campaign_cap_is_atomic_and_thirty_first_visitor_is_rejected():
    api, _ = _api()

    def launch(index: int):
        token = _token(index)
        scenario_id = _session(api, token)["scenario"]["scenario_id"]
        return _start(api, token, scenario_id)

    with ThreadPoolExecutor(max_workers=16) as executor:
        responses = list(executor.map(launch, range(35)))

    accepted = [response for response in responses if response.status == 202]
    exhausted = [response for response in responses if response.status == 429]
    assert len(accepted) == 30
    assert len(exhausted) == 5
    assert {response.body["error"]["code"] for response in exhausted} == {"campaign_exhausted"}
    assert api.workflow.campaign_projection() == {
        "accepted_executions": 30,
        "maximum_executions": 30,
        "remaining_executions": 0,
        "exhausted": True,
    }


def test_assignment_token_nickname_and_caller_controlled_surfaces_fail_closed():
    api, _ = _api()
    token = _token(3)
    assigned = _session(api, token)["scenario"]["scenario_id"]
    different = next(
        scenario.scenario_id for scenario in api.workflow.scenarios if scenario.scenario_id != assigned
    )

    mismatch = _start(api, token, different)
    no_token = _start(api, "short", assigned)
    invalid_nickname = _start(api, token, assigned, "<script>alert(1)</script>")
    attack = json.dumps({"scenario_id": assigned, "script": "private", "model": "override"}).encode()
    extra_fields = api.handle(
        "POST",
        "/api/demo/reviews",
        body=attack,
        content_type="application/json",
        declared_length=len(attack),
        visitor_token=token,
    )

    assert mismatch.body["error"]["code"] == "scenario_assignment_mismatch"
    assert no_token.body["error"]["code"] == "invalid_visitor"
    assert invalid_nickname.body["error"]["code"] == "invalid_nickname"
    assert extra_fields.body["error"]["code"] == "invalid_request"
    assert api.workflow.campaign_projection()["accepted_executions"] == 0


def test_job_status_is_scoped_to_the_visitor_token_and_completed_run_becomes_visible():
    api, clock = _api()
    token = _token(4)
    other = _token(5)
    scenario_id = _session(api, token)["scenario"]["scenario_id"]
    started = _start(api, token, scenario_id).body["data"]["job"]

    forbidden_by_capability = api.handle(
        "GET", f"/api/demo/jobs/{started['job_id']}", visitor_token=other
    )
    assert forbidden_by_capability.status == 404

    clock.monotonic += 10
    completed = api.handle(
        "GET", f"/api/demo/jobs/{started['job_id']}", visitor_token=token
    ).body["data"]["job"]
    assert completed["state"] == "complete"
    assert completed["result_run_id"] in api.workflow.visible_run_ids()
    assert api.workflow.visible_run_ids()[-1] == "11111111-1111-4111-8111-111111111111"
