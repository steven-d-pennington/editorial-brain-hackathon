"""Bounded producer-demo contract for the immutable synthetic review scenario.

The local implementation replays sanitized stages for an already-produced synthetic fixture. It
never invokes AWS, a model, or a database, and every response labels that boundary. A future cloud
adapter can retain this HTTP contract while replacing the replay controller with a transactional
one-job gate around the real review Lambda.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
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
SCENARIO_VERSION = "2026-08-08.1"
STAGE_F_SCENARIO_VERSION = "2026-08-12.1"
STAGE_F_SCENARIO_IDS = tuple(f"planted-review-{episode}" for episode in range(1011, 1023))
MAX_REQUEST_BYTES = 1024
MAX_CAMPAIGN_EXECUTIONS = 30
MAX_NICKNAME_CHARS = 32
VISITOR_TOKEN_HEADER = "X-Demo-Visitor"
_JOB_PATH = "/api/demo/jobs/"
_VISITOR_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{24,64}$")
_NICKNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._'-]{0,31}$")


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
    scenario_id: str
    scenario_version: str
    title: str
    draft_path: Path
    result_run_id: str
    previous_run_ids: tuple[str, ...]
    archive_episode_count: int

    def public_dict(self) -> dict[str, Any]:
        content = self.draft_path.read_bytes()
        text = content.decode("utf-8")
        return {
            "scenario_id": self.scenario_id,
            "scenario_version": self.scenario_version,
            "input_mode": "immutable_synthetic_fixture",
            "title": self.title,
            "show": "Synthetic Lens Demo",
            "archive_episode_count": self.archive_episode_count,
            "checks": ["C1", "C2", "C4"],
            "preview": _safe_preview(text),
            "script": _public_script(text),
            "filename": self.draft_path.name,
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
        job_id_seed: str | None = None,
    ) -> None:
        self.scenario = scenario
        self._monotonic = monotonic
        self._wall_time = wall_time
        self._lock = threading.Lock()
        self._started_monotonic: float | None = None
        self._started_wall_time: float | None = None
        self.job_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                job_id_seed
                or f"editorial-brain:{scenario.scenario_id}:{scenario.scenario_version}",
            )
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
        stage_history = [
            {
                "key": stage.key,
                "label": stage.label,
                "status": "complete",
                "completed_at": _utc_timestamp((started_at or 0) + stage.complete_after_seconds),
                "timing": "replay_schedule",
            }
            for stage in STAGES
            if elapsed >= stage.complete_after_seconds
        ]
        return {
            "job_id": self.job_id,
            "scenario_id": self.scenario.scenario_id,
            "scenario_version": self.scenario.scenario_version,
            "mode": self.mode,
            "state": "complete" if complete else "running",
            "started_at": _utc_timestamp(started_at),
            "notice": (
                "Local walkthrough over a synthetic report fixture. No AWS, database, or model "
                "call is being made; this is Source, not live execution proof."
            ),
            "stages": stage_states,
            "stage_history": stage_history,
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


class CampaignExhaustedError(RuntimeError):
    """Raised when the bounded campaign has reserved all approved executions."""


class ScenarioAssignmentError(ValueError):
    """Raised when a visitor tries to launch a scenario they were not assigned."""


class CampaignReplayWorkflow:
    """Thread-safe local Stage F campaign with best-effort visitor and hard global quotas."""

    mode = "synthetic_fixture_replay"

    def __init__(
        self,
        scenarios: Sequence[DemoScenario],
        *,
        max_executions: int = MAX_CAMPAIGN_EXECUTIONS,
        monotonic: Callable[[], float] = time.monotonic,
        wall_time: Callable[[], float] = time.time,
        token_factory: Callable[[], str] | None = None,
    ) -> None:
        if len(scenarios) != 12:
            raise ValueError("Stage F requires exactly 12 immutable scenarios.")
        if len({scenario.scenario_id for scenario in scenarios}) != len(scenarios):
            raise ValueError("Stage F scenario IDs must be unique.")
        if not 1 <= max_executions <= MAX_CAMPAIGN_EXECUTIONS:
            raise ValueError("Campaign execution limit must be between 1 and 30.")
        self.scenarios = tuple(scenarios)
        self.max_executions = max_executions
        self._monotonic = monotonic
        self._wall_time = wall_time
        self._token_factory = token_factory or (lambda: secrets.token_urlsafe(24))
        self._jobs: dict[str, FixtureReplayWorkflow] = {}
        self._nicknames: dict[str, str | None] = {}
        self._lock = threading.RLock()

    def session(self, visitor_token: str | None) -> tuple[str, DemoScenario, dict[str, Any] | None]:
        token = visitor_token or self._new_token()
        if not valid_visitor_token(token):
            raise ValueError("invalid visitor token")
        scenario = self.assigned_scenario(token)
        with self._lock:
            job = self._jobs.get(token)
        return token, scenario, job.job() if job is not None else None

    def assigned_scenario(self, visitor_token: str) -> DemoScenario:
        if not valid_visitor_token(visitor_token):
            raise ValueError("invalid visitor token")
        digest = hashlib.sha256(visitor_token.encode("ascii")).digest()
        return self.scenarios[int.from_bytes(digest[:8], "big") % len(self.scenarios)]

    def start(
        self,
        visitor_token: str,
        scenario_id: str,
        nickname: str | None,
    ) -> tuple[dict[str, Any], bool]:
        if not valid_visitor_token(visitor_token):
            raise ValueError("invalid visitor token")
        assigned = self.assigned_scenario(visitor_token)
        if scenario_id != assigned.scenario_id:
            raise ScenarioAssignmentError("scenario does not match the server assignment")
        with self._lock:
            existing = self._jobs.get(visitor_token)
            if existing is not None:
                return existing.job(), False
            if len(self._jobs) >= self.max_executions:
                raise CampaignExhaustedError("campaign execution allowance exhausted")
            workflow = FixtureReplayWorkflow(
                assigned,
                monotonic=self._monotonic,
                wall_time=self._wall_time,
                job_id_seed=(
                    f"editorial-brain:stage-f:{assigned.scenario_id}:"
                    f"{assigned.scenario_version}:{visitor_token}"
                ),
            )
            self._jobs[visitor_token] = workflow
            self._nicknames[visitor_token] = nickname
            job, _ = workflow.start()
            return job, True

    def job(self, visitor_token: str, job_id: str) -> dict[str, Any]:
        if not valid_visitor_token(visitor_token):
            raise ValueError("invalid visitor token")
        with self._lock:
            workflow = self._jobs.get(visitor_token)
        if workflow is None or workflow.job_id != job_id:
            raise LookupError("job not found")
        return workflow.job()

    def campaign_projection(self) -> dict[str, int | bool]:
        with self._lock:
            accepted = len(self._jobs)
        return {
            "accepted_executions": accepted,
            "maximum_executions": self.max_executions,
            "remaining_executions": max(0, self.max_executions - accepted),
            "exhausted": accepted >= self.max_executions,
        }

    def visible_run_ids(self) -> tuple[str, ...]:
        completed: list[str] = []
        baseline: list[str] = []
        with self._lock:
            workflows = tuple(self._jobs.values())
        for workflow in workflows:
            if workflow.is_complete() and workflow.scenario.result_run_id not in completed:
                completed.append(workflow.scenario.result_run_id)
            for run_id in workflow.scenario.previous_run_ids:
                if run_id not in baseline:
                    baseline.append(run_id)
        if not workflows:
            for scenario in self.scenarios:
                for run_id in scenario.previous_run_ids:
                    if run_id not in baseline:
                        baseline.append(run_id)
        return tuple((*reversed(completed), *baseline))

    def private_nickname(self, visitor_token: str) -> str | None:
        with self._lock:
            return self._nicknames.get(visitor_token)

    def _new_token(self) -> str:
        for _ in range(8):
            token = self._token_factory()
            if valid_visitor_token(token):
                return token
        raise RuntimeError("visitor token factory did not produce a valid token")


class ProducerDemoApi:
    """HTTP-agnostic API for the legacy scenario or bounded Stage F local campaign."""

    def __init__(self, workflow: FixtureReplayWorkflow | CampaignReplayWorkflow) -> None:
        self.workflow = workflow

    def handle(
        self,
        method: str,
        target: str,
        *,
        body: bytes = b"",
        content_type: str | None = None,
        declared_length: int | None = None,
        visitor_token: str | None = None,
    ) -> ApiResponse:
        headers = _headers()
        method = method.upper()
        path = urlsplit(target).path.rstrip("/") or "/"

        if method == "OPTIONS":
            return ApiResponse(204, None, {**headers, "Allow": "GET, POST, OPTIONS"})

        if path == "/api/demo/scenario":
            if method != "GET":
                return _method_not_allowed("GET, OPTIONS")
            if isinstance(self.workflow, CampaignReplayWorkflow):
                try:
                    token, scenario, job = self.workflow.session(visitor_token)
                except ValueError:
                    return _error(400, "invalid_visitor", "The demo visitor token is invalid.")
                return _ok(
                    {
                        "scenario": scenario.public_dict(),
                        "job": job,
                        "visitor_token": token,
                        "campaign": self.workflow.campaign_projection(),
                    }
                )
            return _ok(
                {
                    "scenario": self.workflow.scenario.public_dict(),
                    "job": self.workflow.job() if self.workflow.is_started() else None,
                }
            )

        if path == "/api/demo/reviews":
            if method != "POST":
                return _method_not_allowed("POST, OPTIONS")
            payload, error = parse_start_request(body, content_type, declared_length)
            if error is not None:
                return error
            assert payload is not None
            if isinstance(self.workflow, CampaignReplayWorkflow):
                if not valid_visitor_token(visitor_token):
                    return _error(400, "invalid_visitor", "A valid demo visitor token is required.")
                try:
                    job, created = self.workflow.start(
                        str(visitor_token),
                        str(payload["scenario_id"]),
                        normalize_nickname(payload.get("nickname")),
                    )
                except ScenarioAssignmentError:
                    return _error(
                        409,
                        "scenario_assignment_mismatch",
                        "The requested scenario does not match this visitor's assignment.",
                    )
                except CampaignExhaustedError:
                    return _error(
                        429,
                        "campaign_exhausted",
                        "The bounded live-review campaign has reached its execution limit.",
                    )
                return ApiResponse(
                    202 if created else 200,
                    _envelope(
                        data={
                            "job": job,
                            "created": created,
                            "campaign": self.workflow.campaign_projection(),
                        }
                    ),
                    headers,
                )
            if set(payload) != {"scenario_id"}:
                return _error(400, "invalid_request", "Only the allowlisted scenario_id field is accepted.")
            if payload["scenario_id"] != SCENARIO_ID:
                return _error(404, "scenario_not_found", "Demo scenario not found.")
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
            if isinstance(self.workflow, CampaignReplayWorkflow):
                if not valid_visitor_token(visitor_token):
                    return _error(400, "invalid_visitor", "A valid demo visitor token is required.")
                try:
                    return _ok({"job": self.workflow.job(str(visitor_token), job_id)})
                except LookupError:
                    return _error(404, "job_not_found", "Demo job not found.")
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
        if run.get("episode_ref") == "1010-draft"
    )
    episodes = [Path(path) for path in episode_paths]
    if not draft.is_file() or not episodes or not all(path.is_file() for path in episodes):
        raise FileNotFoundError("Producer demo requires the public synthetic draft and episode fixtures.")
    return FixtureReplayWorkflow(
        DemoScenario(
            SCENARIO_ID,
            SCENARIO_VERSION,
            "1011 — The Verification Tax",
            draft,
            run_id,
            previous_run_ids,
            len(episodes),
        ),
        monotonic=monotonic,
        wall_time=wall_time,
    )


def create_campaign_workflow(
    *,
    repo_root: str | Path,
    manifest_path: str | Path,
    report_fixture_path: str | Path,
    episode_paths: Sequence[str | Path],
    max_executions: int = MAX_CAMPAIGN_EXECUTIONS,
    monotonic: Callable[[], float] = time.monotonic,
    wall_time: Callable[[], float] = time.time,
    token_factory: Callable[[], str] | None = None,
) -> CampaignReplayWorkflow:
    """Load and integrity-check the source-controlled Stage F registry for local replay."""
    root = Path(repo_root).resolve()
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    entries = manifest.get("scenarios")
    if not isinstance(entries, list) or len(entries) != 12:
        raise ValueError("Stage F manifest must contain exactly 12 scenarios.")
    fixture = json.loads(Path(report_fixture_path).read_text(encoding="utf-8"))
    runs = fixture.get("runs")
    if not isinstance(runs, list):
        raise ValueError("Stage F report fixture must contain a runs array.")
    by_episode_ref = {str(run.get("episode_ref")): run for run in runs}
    if len(by_episode_ref) != len(runs):
        raise ValueError("Stage F report episode_ref values must be unique.")
    baseline = by_episode_ref.get("1010-draft")
    if baseline is None:
        raise ValueError("Stage F requires the 1010 completed baseline report.")
    baseline_run_id = str(uuid.UUID(str(baseline["run_id"])))
    episodes = [Path(path) for path in episode_paths]
    if not episodes or not all(path.is_file() for path in episodes):
        raise FileNotFoundError("Stage F requires the public synthetic episode fixtures.")

    scenarios: list[DemoScenario] = []
    paths_seen: set[Path] = set()
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ValueError("Each Stage F scenario entry must be an object.")
        relative = Path(str(entry.get("draft_path", "")))
        draft = (root / relative).resolve()
        if root not in draft.parents or not draft.is_file():
            raise FileNotFoundError("Stage F draft paths must resolve to repository files.")
        if draft in paths_seen:
            raise ValueError("Stage F draft paths must be unique.")
        paths_seen.add(draft)
        digest = hashlib.sha256(draft.read_bytes()).hexdigest()
        if digest != entry.get("sha256"):
            raise ValueError(f"Stage F digest mismatch for {relative.as_posix()}")
        episode_ref = str(entry.get("result_episode_ref", ""))
        result = by_episode_ref.get(episode_ref)
        if result is None:
            raise ValueError(f"Stage F report fixture is missing {episode_ref}")
        scenarios.append(
            DemoScenario(
                scenario_id=str(entry["scenario_id"]),
                scenario_version=str(entry["scenario_version"]),
                title=str(entry["title"]),
                draft_path=draft,
                result_run_id=str(uuid.UUID(str(result["run_id"]))),
                previous_run_ids=(baseline_run_id,),
                archive_episode_count=len(episodes),
            )
        )
    return CampaignReplayWorkflow(
        scenarios,
        max_executions=max_executions,
        monotonic=monotonic,
        wall_time=wall_time,
        token_factory=token_factory,
    )


def parse_start_request(
    body: bytes,
    content_type: str | None,
    declared_length: int | None,
) -> tuple[Mapping[str, Any] | None, ApiResponse | None]:
    if declared_length is not None and declared_length > MAX_REQUEST_BYTES:
        return None, _error(413, "request_too_large", "Request body exceeds the 1 KiB limit.")
    if len(body) > MAX_REQUEST_BYTES:
        return None, _error(413, "request_too_large", "Request body exceeds the 1 KiB limit.")
    media_type = str(content_type or "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        return None, _error(415, "unsupported_media_type", "Content-Type must be application/json.")
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None, _error(400, "invalid_json", "Request body must be valid JSON with unique keys.")
    if not isinstance(payload, Mapping) or "scenario_id" not in payload or not set(payload) <= {
        "scenario_id",
        "nickname",
    }:
        return None, _error(
            400,
            "invalid_request",
            "Only scenario_id and an optional private nickname are accepted.",
        )
    if not isinstance(payload["scenario_id"], str) or not payload["scenario_id"]:
        return None, _error(400, "invalid_request", "scenario_id must be a non-empty string.")
    if "nickname" in payload:
        try:
            normalize_nickname(payload["nickname"])
        except ValueError:
            return None, _error(
                400,
                "invalid_nickname",
                "Nickname must be 1–32 conservative display characters or omitted.",
            )
    return payload, None


def validate_start_request(
    body: bytes,
    content_type: str | None,
    declared_length: int | None,
) -> ApiResponse | None:
    """Backward-compatible Stage E validator for the single canonical scenario."""
    payload, error = parse_start_request(body, content_type, declared_length)
    if error is not None:
        return error
    assert payload is not None
    if set(payload) != {"scenario_id"}:
        return _error(400, "invalid_request", "Only the allowlisted scenario_id field is accepted.")
    if payload["scenario_id"] != SCENARIO_ID:
        return _error(404, "scenario_not_found", "Demo scenario not found.")
    return None


def valid_visitor_token(value: Any) -> bool:
    return isinstance(value, str) and bool(_VISITOR_TOKEN_RE.fullmatch(value))


def normalize_nickname(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("nickname must be a string")
    nickname = " ".join(value.strip().split())
    if not nickname:
        return None
    if len(nickname) > MAX_NICKNAME_CHARS or not _NICKNAME_RE.fullmatch(nickname):
        raise ValueError("nickname is outside the private display-name policy")
    return nickname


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
    stage_history = _project_stage_history(item, stages)
    return {
        "job_id": str(item["job_id"]),
        "scenario_id": str(item.get("scenario_id") or SCENARIO_ID),
        "scenario_version": str(item.get("scenario_version") or SCENARIO_VERSION),
        "mode": "live_execution",
        "state": state,
        "started_at": item.get("created_at"),
        "notice": notice,
        "stages": stages,
        "stage_history": stage_history,
        "result_run_id": item.get("result_run_id") if state == "complete" else None,
        "safe_error_code": item.get("safe_error_code") if state == "failed" else None,
        "telemetry": telemetry,
    }


def _project_stage_history(
    item: Mapping[str, Any], stage_states: Sequence[Mapping[str, str]]
) -> list[dict[str, str | None]]:
    """Return one safe completion receipt per stage without inventing timestamps."""

    allowed = {stage.key: stage for stage in STAGES}
    recorded: dict[str, dict[str, str | None]] = {}
    raw_history = item.get("stage_history")
    if isinstance(raw_history, Sequence) and not isinstance(raw_history, (str, bytes)):
        for raw in raw_history:
            if not isinstance(raw, Mapping):
                continue
            key = str(raw.get("key") or "")
            completed_at = raw.get("completed_at")
            if key not in allowed or raw.get("status") != "complete":
                continue
            if completed_at is not None and not isinstance(completed_at, str):
                continue
            stage = allowed[key]
            recorded[key] = {
                "key": key,
                "label": stage.label,
                "status": "complete",
                "completed_at": completed_at,
                "timing": "recorded_transition",
            }

    completed = {
        str(stage.get("key"))
        for stage in stage_states
        if stage.get("status") == "complete"
    }
    for key in completed - recorded.keys():
        stage = allowed.get(key)
        if stage is None:
            continue
        recorded[key] = {
            "key": key,
            "label": stage.label,
            "status": "complete",
            "completed_at": None,
            "timing": "completion_state_only",
        }
    return [recorded[stage.key] for stage in STAGES if stage.key in recorded]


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


def _public_script(text: str) -> str:
    """Remove fixture-only front matter/comments while preserving the complete public script."""
    lines: list[str] = []
    in_front_matter = False
    front_matter_seen = False
    in_comment = False
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if stripped == "---" and not front_matter_seen:
            in_front_matter = True
            front_matter_seen = True
            continue
        if stripped == "---" and in_front_matter:
            in_front_matter = False
            continue
        if in_front_matter:
            continue
        if stripped.startswith("<!--"):
            in_comment = True
        if in_comment:
            if stripped.endswith("-->"):
                in_comment = False
            continue
        lines.append(line)
    return "\n".join(lines).strip()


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
