"""Local static-server integration test; no AWS or database required."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from editorial_brain.local_demo import create_server
from editorial_brain.producer_demo import ProducerDemoApi, SCENARIO_ID, create_fixture_workflow
from editorial_brain.report_api import FileReportSource

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "sample-corpus" / "demo" / "review-runs.json"
PREVIOUS_RUN_ID = "11111111-1111-4111-8111-111111111111"
NEW_RUN_ID = "22222222-2222-4222-8222-222222222222"


class Clock:
    def __init__(self) -> None:
        self.monotonic = 100.0
        self.wall = 1_785_654_000.0

    def monotonic_now(self) -> float:
        return self.monotonic

    def wall_now(self) -> float:
        return self.wall


def _producer_api() -> tuple[ProducerDemoApi, Clock]:
    clock = Clock()
    workflow = create_fixture_workflow(
        draft_path=ROOT / "sample-corpus" / "drafts" / "1011-draft.md",
        report_fixture_path=FIXTURE,
        episode_paths=sorted((ROOT / "sample-corpus" / "episodes").glob("*.md")),
        monotonic=clock.monotonic_now,
        wall_time=clock.wall_now,
    )
    return ProducerDemoApi(workflow), clock


def test_local_server_serves_ui_read_model_and_bounded_producer_api():
    producer_api, clock = _producer_api()
    server = create_server(
        FileReportSource(FIXTURE, visible_run_ids=producer_api.workflow.visible_run_ids),
        host="127.0.0.1",
        port=0,
        ui_dir=ROOT / "ui",
        producer_api=producer_api,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(f"{base}/", timeout=5) as response:
            html = response.read().decode("utf-8")
        with urllib.request.urlopen(f"{base}/api/runs", timeout=5) as response:
            payload = json.load(response)

        assert "Editorial Brain" in html
        assert [run["run_id"] for run in payload["data"]["runs"]] == [PREVIOUS_RUN_ID]
        assert payload["data"]["runs"][0]["episode_ref"] == "1010-draft"

        with urllib.request.urlopen(f"{base}/api/demo/scenario", timeout=5) as response:
            scenario = json.load(response)["data"]["scenario"]
        assert scenario["scenario_id"] == SCENARIO_ID

        body = json.dumps({"scenario_id": SCENARIO_ID}).encode("utf-8")
        start = urllib.request.Request(
            f"{base}/api/demo/reviews",
            method="POST",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(start, timeout=5) as response:
            job = json.load(response)["data"]["job"]
        assert job["mode"] == "synthetic_fixture_replay"

        with urllib.request.urlopen(f"{base}/api/runs", timeout=5) as response:
            running_runs = json.load(response)["data"]["runs"]
        assert [run["run_id"] for run in running_runs] == [PREVIOUS_RUN_ID]

        clock.monotonic += 10
        with urllib.request.urlopen(f"{base}/api/runs", timeout=5) as response:
            completed_runs = json.load(response)["data"]["runs"]
        assert [run["run_id"] for run in completed_runs] == [NEW_RUN_ID, PREVIOUS_RUN_ID]
        assert [run["episode_ref"] for run in completed_runs] == ["1011-draft", "1010-draft"]

        request = urllib.request.Request(f"{base}/api/runs", method="POST", data=b"{}")
        try:
            urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as exc:
            assert exc.code == 405
            assert json.load(exc)["error"]["code"] == "method_not_allowed"
        else:  # pragma: no cover - defensive assertion
            raise AssertionError("the read-only API accepted POST")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
