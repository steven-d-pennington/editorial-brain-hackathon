"""Bounded producer-demo contract for the immutable synthetic review scenario.

The local implementation replays sanitized stages for an already-produced synthetic fixture. It
never invokes AWS, a model, or a database, and every response labels that boundary. A future cloud
adapter can retain this HTTP contract while replacing the replay controller with a transactional
one-job gate around the real review Lambda.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .report_api import ApiResponse, SCHEMA_VERSION

SCENARIO_ID = "planted-review-1011"
SCENARIO_VERSION = "2026-08-03.14"
MAX_REQUEST_BYTES = 1024
_JOB_PATH = "/api/demo/jobs/"


@dataclass(frozen=True)
class ReplayStage:
    key: str
    label: str
    safe_detail: str
    complete_after_seconds: float


STAGES = (
    ReplayStage(
        "input",
        "Sample input verified",
        "Pinned public fixture and scenario allowlist matched.",
        0.7,
    ),
    ReplayStage(
        "parse",
        "Draft parsed",
        "Synthetic draft prepared for the configured editorial checks.",
        1.7,
    ),
    ReplayStage(
        "continuity",
        "Continuity retrieval",
        "Searches episodic memory for prior coverage.",
        3.2,
    ),
    ReplayStage(
        "contradiction",
        "Contradiction adjudication",
        "Evaluates retrieved prior claims for contradiction.",
        5.1,
    ),
    ReplayStage(
        "style",
        "House-style checks",
        "Applies deterministic style rules to the draft.",
        6.5,
    ),
    ReplayStage(
        "report",
        "Report committed",
        "Makes the allowlisted synthetic fixture report available for inspection.",
        7.5,
    ),
)


@dataclass(frozen=True)
class DemoScenario:
    draft_path: Path
    result_run_id: str
    previous_run_ids: tuple[str, ...]
    archive_episode_count: int

    def public_dict(self) -> dict[str, Any]:
        content = self.draft_path.read_bytes()
        text = content.decode("utf-8")
        return {
            "scenario_id": SCENARIO_ID,
            "scenario_version": SCENARIO_VERSION,
            "input_mode": "immutable_synthetic_fixture",
            "title": "1011 — The Verification Tax",
            "show": "Synthetic Lens Demo",
            "archive_episode_count": self.archive_episode_count,
            "checks": ["C1", "C2", "C4"],
            "preview": _safe_preview(text),
            "fixture_sha256_prefix": hashlib.sha256(content).hexdigest()[:12],
            "editable": False,
        }


class FixtureReplayWorkflow:
    """One in-memory canonical job whose progress is derived from elapsed time."""

    mode = "synthetic_fixture_replay"

    def __init__(
        self,
        scenario: DemoScenario,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        wall_time: Callable[[], float] = time.time,
    ) -> None:
        self.scenario = scenario
        self._monotonic = monotonic
        self._wall_time = wall_time
        self._lock = threading.Lock()
        self._started_monotonic: float | None = None
        self._started_wall_time: float | None = None
        self.job_id = str(
            uuid.uuid5(uuid.NAMESPACE_URL, f"editorial-brain:{SCENARIO_ID}:{SCENARIO_VERSION}")
        )

    def start(self) -> tuple[dict[str, Any], bool]:
        with self._lock:
            created = self._started_monotonic is None
            if created:
                self._started_monotonic = self._monotonic()
                self._started_wall_time = self._wall_time()
        return self.job(), created

    def job(self) -> dict[str, Any]:
        with self._lock:
            if self._started_monotonic is None:
                raise LookupError("The canonical demo job has not been started.")
            elapsed = max(0.0, self._monotonic() - self._started_monotonic)
            started_at = self._started_wall_time

        stage_states = []
        previous_complete_after = 0.0
        for stage in STAGES:
            if elapsed >= stage.complete_after_seconds:
                status = "complete"
            elif elapsed >= previous_complete_after:
                status = "running"
            else:
                status = "pending"
            stage_states.append(
                {
                    "key": stage.key,
                    "label": stage.label,
                    "status": status,
                    "safe_detail": stage.safe_detail,
                }
            )
            previous_complete_after = stage.complete_after_seconds

        complete = elapsed >= STAGES[-1].complete_after_seconds
        return {
            "job_id": self.job_id,
            "scenario_id": SCENARIO_ID,
            "scenario_version": SCENARIO_VERSION,
            "mode": self.mode,
            "state": "complete" if complete else "running",
            "started_at": _utc_timestamp(started_at),
            "notice": (
                "Local walkthrough over a synthetic report fixture. No AWS, database, or model "
                "call is being made; this is Source, not live execution proof."
            ),
            "stages": stage_states,
            "result_run_id": self.scenario.result_run_id if complete else None,
        }

    def is_started(self) -> bool:
        with self._lock:
            return self._started_monotonic is not None

    def is_complete(self) -> bool:
        with self._lock:
            if self._started_monotonic is None:
                return False
            return self._monotonic() - self._started_monotonic >= STAGES[-1].complete_after_seconds

    def visible_run_ids(self) -> tuple[str, ...]:
        if self.is_complete():
            return (self.scenario.result_run_id, *self.scenario.previous_run_ids)
        return self.scenario.previous_run_ids


class ProducerDemoApi:
    """HTTP-agnostic API for the immutable scenario and canonical local replay job."""

    def __init__(self, workflow: FixtureReplayWorkflow) -> None:
        self.workflow = workflow

    def handle(
        self,
        method: str,
        target: str,
        *,
        body: bytes = b"",
        content_type: str | None = None,
        declared_length: int | None = None,
    ) -> ApiResponse:
        headers = _headers()
        method = method.upper()
        path = urlsplit(target).path.rstrip("/") or "/"

        if method == "OPTIONS":
            return ApiResponse(204, None, {**headers, "Allow": "GET, POST, OPTIONS"})

        if path == "/api/demo/scenario":
            if method != "GET":
                return _method_not_allowed("GET, OPTIONS")
            return _ok(
                {
                    "scenario": self.workflow.scenario.public_dict(),
                    "job": self.workflow.job() if self.workflow.is_started() else None,
                }
            )

        if path == "/api/demo/reviews":
            if method != "POST":
                return _method_not_allowed("POST, OPTIONS")
            error = validate_start_request(body, content_type, declared_length)
            if error is not None:
                return error
            job, created = self.workflow.start()
            return ApiResponse(
                202 if created else 200,
                _envelope(data={"job": job, "created": created}),
                headers,
            )

        if path.startswith(_JOB_PATH):
            if method != "GET":
                return _method_not_allowed("GET, OPTIONS")
            raw_job_id = path[len(_JOB_PATH) :]
            try:
                job_id = str(uuid.UUID(raw_job_id))
            except ValueError:
                return _error(400, "invalid_job_id", "job_id must be a UUID.")
            if job_id != self.workflow.job_id or not self.workflow.is_started():
                return _error(404, "job_not_found", "Demo job not found.")
            return _ok({"job": self.workflow.job()})

        return _error(404, "not_found", "Route not found.")


def create_fixture_workflow(
    *,
    draft_path: str | Path,
    report_fixture_path: str | Path,
    episode_paths: Sequence[str | Path],
    monotonic: Callable[[], float] = time.monotonic,
    wall_time: Callable[[], float] = time.time,
) -> FixtureReplayWorkflow:
    draft = Path(draft_path)
    fixture = json.loads(Path(report_fixture_path).read_text(encoding="utf-8"))
    runs = fixture.get("runs")
    if not isinstance(runs, list) or len(runs) < 2:
        raise ValueError("Producer demo report fixture must contain a prior and a new review run.")
    result_runs = [run for run in runs if run.get("episode_ref") == "1011-draft"]
    if len(result_runs) != 1:
        raise ValueError("Producer demo report fixture must contain exactly one 1011-draft run.")
    run_id = str(uuid.UUID(str(result_runs[0]["run_id"])))
    previous_run_ids = tuple(
        str(uuid.UUID(str(run["run_id"])))
        for run in runs
        if str(run.get("run_id")) != run_id
    )
    episodes = [Path(path) for path in episode_paths]
    if not draft.is_file() or not episodes or not all(path.is_file() for path in episodes):
        raise FileNotFoundError("Producer demo requires the public synthetic draft and episode fixtures.")
    return FixtureReplayWorkflow(
        DemoScenario(draft, run_id, previous_run_ids, len(episodes)),
        monotonic=monotonic,
        wall_time=wall_time,
    )


def validate_start_request(
    body: bytes,
    content_type: str | None,
    declared_length: int | None,
) -> ApiResponse | None:
    if declared_length is not None and declared_length > MAX_REQUEST_BYTES:
        return _error(413, "request_too_large", "Request body exceeds the 1 KiB limit.")
    if len(body) > MAX_REQUEST_BYTES:
        return _error(413, "request_too_large", "Request body exceeds the 1 KiB limit.")
    media_type = str(content_type or "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        return _error(415, "unsupported_media_type", "Content-Type must be application/json.")
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return _error(400, "invalid_json", "Request body must be valid JSON with unique keys.")
    if not isinstance(payload, Mapping) or set(payload) != {"scenario_id"}:
        return _error(
            400,
            "invalid_request",
            "Only the allowlisted scenario_id field is accepted.",
        )
    if payload["scenario_id"] != SCENARIO_ID:
        return _error(404, "scenario_not_found", "Demo scenario not found.")
    return None


def public_scenario(*, fixture_sha256: str, archive_episode_count: int = 9) -> dict[str, Any]:
    """Return the deployed scenario projection without exposing an S3 key or full digest."""
    if len(fixture_sha256) != 64 or any(c not in "0123456789abcdef" for c in fixture_sha256):
        raise ValueError("fixture_sha256 must be a lowercase SHA-256 digest")
    return {
        "scenario_id": SCENARIO_ID,
        "scenario_version": SCENARIO_VERSION,
        "input_mode": "immutable_synthetic_fixture",
        "title": "1011 — The Verification Tax",
        "show": "Synthetic Lens Demo",
        "archive_episode_count": archive_episode_count,
        "checks": ["C1", "C2", "C4"],
        "preview": (
            "MAYA ORTIZ: The reality is that verification has become the expensive part of "
            "automation. The models are cheap; deciding whether to trust them is where the budget goes."
        ),
        "fixture_sha256_prefix": fixture_sha256[:12],
        "editable": False,
    }


def live_job_projection(item: Mapping[str, Any]) -> dict[str, Any]:
    """Project a DynamoDB control item into the sanitized public job contract."""
    state = str(item.get("state", "queued"))
    completed = set(item.get("completed_stages") or ())
    current = str(item.get("current_stage") or "input")
    stages: list[dict[str, str]] = []
    for stage in STAGES:
        if state == "complete" or stage.key in completed:
            status = "complete"
        elif state == "failed":
            status = "failed" if stage.key == current else "pending"
        elif stage.key == current:
            status = "running"
        else:
            status = "pending"
        stages.append(
            {
                "key": stage.key,
                "label": stage.label,
                "status": status,
                "safe_detail": stage.safe_detail,
            }
        )
    notice = {
        "queued": "Authenticated request accepted. Waiting for the bounded review worker.",
        "dispatching": "Pinned input verified. Starting the bounded review worker.",
        "dispatched": "Pinned input verified. The bounded review is starting.",
        "running": "Live review in progress over the immutable synthetic scenario.",
        "complete": "Live review completed and its allowlisted report is ready.",
        "failed": "The bounded review stopped safely. No raw provider or database error is exposed.",
    }.get(state, "Bounded review state is available.")
    telemetry = {
        "active_check": current,
        "unit_cursor": int(item.get("unit_cursor") or 0),
        "unit_total": int(item.get("unit_total") or 0),
        "model": item.get("model_id"),
        "model_calls": int(item.get("model_calls") or 0),
        "input_tokens": int(item.get("input_tokens") or 0),
        "output_tokens": int(item.get("output_tokens") or 0),
        "provider_latency_ms": int(item.get("provider_latency_ms") or 0),
        "recovered_retries": int(item.get("recovered_retries") or 0),
        "reasoning_mode": str(item.get("reasoning_mode") or "standard"),
        "last_updated_at": item.get("updated_at") or item.get("created_at"),
    }
    return {
        "job_id": str(item["job_id"]),
        "scenario_id": SCENARIO_ID,
        "scenario_version": SCENARIO_VERSION,
        "mode": "live_execution",
        "state": state,
        "started_at": item.get("created_at"),
        "notice": notice,
        "stages": stages,
        "result_run_id": item.get("result_run_id") if state == "complete" else None,
        "safe_error_code": item.get("safe_error_code") if state == "failed" else None,
        "telemetry": telemetry,
    }


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _safe_preview(text: str) -> str:
    public_lines: list[str] = []
    in_front_matter = False
    front_matter_seen = False
    in_comment = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line == "---" and not front_matter_seen:
            in_front_matter = True
            front_matter_seen = True
            continue
        if line == "---" and in_front_matter:
            in_front_matter = False
            continue
        if in_front_matter:
            continue
        if line.startswith("<!--"):
            in_comment = True
        if in_comment:
            if line.endswith("-->"):
                in_comment = False
            continue
        if line and not line.startswith("#"):
            public_lines.append(line)
    preview = " ".join(public_lines[:8]).replace("**", "")
    return preview[:700] + ("…" if len(preview) > 700 else "")


def _utc_timestamp(value: float | None) -> str | None:
    if value is None:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(value))


def _headers() -> dict[str, str]:
    return {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }


def _envelope(*, data: Any = None, error: Any = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    payload["error" if error is not None else "data"] = error if error is not None else data
    return payload


def _ok(data: Any) -> ApiResponse:
    return ApiResponse(200, _envelope(data=data), _headers())


def _error(status: int, code: str, message: str) -> ApiResponse:
    return ApiResponse(status, _envelope(error={"code": code, "message": message}), _headers())


def _method_not_allowed(allow: str) -> ApiResponse:
    response = _error(405, "method_not_allowed", "Method not allowed for this demo route.")
    return ApiResponse(response.status, response.body, {**response.headers, "Allow": allow})
