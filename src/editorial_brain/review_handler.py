"""Lambda entry point for the review agent (S1-10, FR7).

Event:
    {"script_key": "drafts/SAMPLE/1010-draft.md", "episode_ref": "1010-draft"}

`episode_ref` is the resume key: invoking twice with the same ref continues the existing run rather
than starting a second one (FR10). It defaults to the script key's basename, so an ordinary retry —
including an automatic Lambda retry after a timeout — resumes instead of duplicating work.

Reports are written to `reports/{episode_ref}/{run_id}.{json,md}` in the scripts bucket and to
`review_runs` in the database.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import uuid
from typing import Any

from .config import Config
from .db import CockroachRepository, connect
from .ingest_handler import _database_url
from .producer_demo import (
    SCENARIO_ID,
    SCENARIO_VERSION,
    STAGE_F_SCENARIO_IDS,
    STAGE_F_SCENARIO_VERSION,
)
from .review.assembly import build_review_runner
from .review.report import build_report, render_markdown

log = logging.getLogger()
log.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    demo_job = _validated_demo_job(event.get("demo_job"))
    demo_attempt = _begin_demo_job(demo_job) if demo_job is not None else None
    if demo_job is not None and demo_attempt is None:
        log.info(
            "demo job %s is already active or terminal; duplicate invocation ignored",
            demo_job["job_id"],
        )
        return {"status": "duplicate_ignored", "job_id": demo_job["job_id"]}
    try:
        return _run_review(event, context, demo_job, demo_attempt)
    except Exception:  # noqa: BLE001
        if demo_job is not None:
            _update_demo_job(
                demo_job,
                state="failed",
                current_stage="continuity",
                safe_error_code="review_execution_failed",
            )
        raise


def _run_review(
    event: dict[str, Any],
    context: Any,
    demo_job: dict[str, str] | None,
    demo_attempt: int | None,
) -> dict[str, Any]:
    config = Config.from_env()

    script_key = event.get("script_key")
    if not script_key:
        raise RuntimeError("event must include 'script_key'")

    bucket = event.get("bucket") or config.scripts_bucket
    if not bucket:
        raise RuntimeError("no bucket: set SCRIPTS_BUCKET or pass 'bucket' in the event")

    episode_ref = event.get("episode_ref") or os.path.basename(script_key).rsplit(".", 1)[0]

    import boto3  # noqa: PLC0415

    s3 = boto3.client("s3")
    get_args = {"Bucket": bucket, "Key": script_key}
    if event.get("script_version_id"):
        get_args["VersionId"] = event["script_version_id"]
    draft_bytes = s3.get_object(**get_args)["Body"].read()
    expected_sha256 = event.get("expected_sha256")
    if expected_sha256 and hashlib.sha256(draft_bytes).hexdigest() != expected_sha256:
        raise RuntimeError("review input does not match the pinned digest")
    draft_text = draft_bytes.decode("utf-8")
    if demo_job is not None:
        _update_demo_job(
            demo_job,
            state="running",
            current_stage="continuity",
            completed_stages=["input", "parse"],
            completed_stage_event="parse",
        )

    # The runner parks itself before the deadline rather than being killed mid-call (ADR-003).
    remaining_ms = None
    if context is not None and hasattr(context, "get_remaining_time_in_millis"):
        remaining_ms = context.get_remaining_time_in_millis

    conn = connect(_database_url(config))
    try:
        repo = CockroachRepository(conn)
        runner, _audit = build_review_runner(
            repo,
            config,
            remaining_ms=remaining_ms,
            audit_observer=(
                (lambda record: _record_demo_model_call(demo_job, record))
                if demo_job is not None
                else None
            ),
            progress_sink=(
                (lambda progress: _record_demo_progress(demo_job, progress))
                if demo_job is not None
                else None
            ),
        )
        result = runner.run(draft_text, episode_ref, script_key=script_key)
    finally:
        conn.close()

    report = build_report(result, draft_title=episode_ref, script_key=script_key)
    prefix = f"reports/{episode_ref}/{result.run_id}"

    s3.put_object(
        Bucket=bucket,
        Key=f"{prefix}.json",
        Body=json.dumps(report, indent=2).encode("utf-8"),
        ContentType="application/json",
    )
    s3.put_object(
        Bucket=bucket,
        Key=f"{prefix}.md",
        Body=render_markdown(result, draft_title=episode_ref, script_key=script_key).encode("utf-8"),
        ContentType="text/markdown",
    )

    log.info(
        "review %s: status=%s findings=%s report=s3://%s/%s.json",
        result.run_id, result.status, len(result.findings), bucket, prefix,
    )

    if demo_job is not None:
        if result.status == "complete":
            _update_demo_job(
                demo_job,
                state="complete",
                current_stage="report",
                completed_stages=[
                    "input",
                    "parse",
                    "continuity",
                    "contradiction",
                    "style",
                    "report",
                ],
                result_run_id=result.run_id,
                completed_stage_event="report",
            )
        else:
            if demo_attempt is not None and demo_attempt < 3 and context is not None:
                _update_demo_job(
                    demo_job,
                    state="dispatched",
                    current_stage=_current_stage(result.checks_state),
                    completed_stages=_completed_stages(result.checks_state),
                )
                boto3.client("lambda").invoke(
                    FunctionName=context.function_name,
                    InvocationType="Event",
                    Payload=json.dumps(event, separators=(",", ":")).encode("utf-8"),
                )
            else:
                _update_demo_job(
                    demo_job,
                    state="failed",
                    current_stage=_current_stage(result.checks_state),
                    completed_stages=_completed_stages(result.checks_state),
                    safe_error_code="review_resume_limit_reached",
                )

    return {
        "run_id": result.run_id,
        "episode_ref": episode_ref,
        "status": result.status,
        "resumed": result.resumed,
        "summary": report["summary"],
        "report_json": f"s3://{bucket}/{prefix}.json",
        "report_markdown": f"s3://{bucket}/{prefix}.md",
    }


def _validated_demo_job(value: Any) -> dict[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {
        "scenario_key",
        "job_id",
        "scenario_id",
        "scenario_version",
    }:
        raise RuntimeError("invalid demo job envelope")
    job_id = str(uuid.UUID(str(value["job_id"])))
    scenario_key = str(value["scenario_key"])
    expected_key = f"{SCENARIO_ID}#{SCENARIO_VERSION}"
    expected_job_id = str(
        uuid.uuid5(uuid.NAMESPACE_URL, f"editorial-brain:{SCENARIO_ID}:{SCENARIO_VERSION}")
    )
    scenario_id = str(value["scenario_id"])
    scenario_version = str(value["scenario_version"])
    legacy = (
        scenario_key == expected_key
        and job_id == expected_job_id
        and scenario_id == SCENARIO_ID
        and scenario_version == SCENARIO_VERSION
    )
    stage_f = (
        scenario_key == f"JOB#{job_id}"
        and scenario_id in STAGE_F_SCENARIO_IDS
        and scenario_version == STAGE_F_SCENARIO_VERSION
    )
    if not (legacy or stage_f):
        raise RuntimeError("unrecognized demo scenario")
    if not os.environ.get("PRODUCER_JOB_TABLE", "").strip():
        raise RuntimeError("demo job table is not configured")
    return {
        "scenario_key": scenario_key,
        "job_id": job_id,
        "scenario_id": scenario_id,
        "scenario_version": scenario_version,
    }


def _begin_demo_job(job: dict[str, str]) -> int | None:
    import boto3  # noqa: PLC0415

    table = boto3.resource("dynamodb").Table(os.environ["PRODUCER_JOB_TABLE"])
    try:
        response = table.update_item(
            Key={"scenario_key": job["scenario_key"]},
            UpdateExpression=(
                "SET #state = :running, current_stage = :parse, "
                "review_attempts = review_attempts + :one REMOVE safe_error_code"
            ),
            ConditionExpression=(
                "job_id = :job_id AND #state IN (:dispatching, :dispatched, :failed) "
                "AND review_attempts < :max_attempts AND attribute_not_exists(result_run_id)"
            ),
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={
                ":job_id": job["job_id"],
                ":dispatching": "dispatching",
                ":dispatched": "dispatched",
                ":failed": "failed",
                ":running": "running",
                ":parse": "parse",
                ":one": 1,
                ":max_attempts": 3,
            },
            ReturnValues="UPDATED_NEW",
        )
        return int(response["Attributes"]["review_attempts"])
    except Exception as exc:  # noqa: BLE001
        response = getattr(exc, "response", {})
        if response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return None
        raise


def _update_demo_job(
    job: dict[str, str],
    *,
    state: str,
    current_stage: str,
    completed_stages: list[str] | None = None,
    safe_error_code: str | None = None,
    result_run_id: str | None = None,
    completed_stage_event: str | None = None,
) -> None:
    import boto3  # noqa: PLC0415

    names = {"#state": "state"}
    values: dict[str, Any] = {
        ":state": state,
        ":stage": current_stage,
        ":job_id": job["job_id"],
        ":updated_at": _utc_now(),
    }
    assignments = [
        "#state = :state",
        "current_stage = :stage",
        "updated_at = :updated_at",
    ]
    if completed_stages is not None:
        assignments.append("completed_stages = :completed")
        values[":completed"] = completed_stages
    if safe_error_code is not None:
        assignments.append("safe_error_code = :error")
        values[":error"] = safe_error_code
    if result_run_id is not None:
        assignments.append("result_run_id = :run_id")
        values[":run_id"] = result_run_id
    if completed_stage_event is not None:
        assignments.append(
            "stage_history = list_append(if_not_exists(stage_history, :empty_history), :history)"
        )
        values[":empty_history"] = []
        values[":history"] = [_stage_completion(completed_stage_event, values[":updated_at"])]
    boto3.resource("dynamodb").Table(os.environ["PRODUCER_JOB_TABLE"]).update_item(
        Key={"scenario_key": job["scenario_key"]},
        UpdateExpression="SET " + ", ".join(assignments),
        ConditionExpression="job_id = :job_id",
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
    )


def _record_demo_model_call(job: dict[str, str], record: dict[str, Any]) -> None:
    """Add safe aggregate model telemetry to the canonical demo job.

    Prompt content and provider responses never cross this boundary. The durable CockroachDB audit
    row remains authoritative; this DynamoDB projection exists only to make live progress legible.
    """
    import boto3  # noqa: PLC0415

    latency_ms = max(0, int(round(float(record.get("latency_ms") or 0))))
    retry_count = max(0, int(record.get("retry_count") or 0))
    values: dict[str, Any] = {
        ":job_id": job["job_id"],
        ":one": 1,
        ":input": max(0, int(record.get("input_tokens") or 0)),
        ":output": max(0, int(record.get("output_tokens") or 0)),
        ":latency": latency_ms,
        ":retries": retry_count,
        ":model": str(record.get("model") or "unknown"),
        ":reasoning": str(record.get("reasoning_mode") or "standard"),
        ":updated_at": _utc_now(),
    }
    boto3.resource("dynamodb").Table(os.environ["PRODUCER_JOB_TABLE"]).update_item(
        Key={"scenario_key": job["scenario_key"]},
        UpdateExpression=(
            "SET model_id = :model, reasoning_mode = :reasoning, updated_at = :updated_at "
            "ADD model_calls :one, input_tokens :input, output_tokens :output, "
            "provider_latency_ms :latency, recovered_retries :retries"
        ),
        ConditionExpression="job_id = :job_id",
        ExpressionAttributeValues=values,
    )


def _record_demo_progress(job: dict[str, str], progress: dict[str, Any]) -> None:
    """Project safe per-check cursor progress without exposing draft or retrieval payloads."""
    import boto3  # noqa: PLC0415

    checks_state = dict(progress.get("checks_state") or {})
    current_stage = _current_stage(checks_state)
    current_check_stage = {"C1": "continuity", "C2": "contradiction", "C4": "style"}.get(
        str(progress.get("check")), "continuity"
    )
    cursor = max(0, int(progress.get("cursor") or 0))
    total = max(0, int(progress.get("total") or 0))
    if current_stage != current_check_stage:
        cursor = 0
        total = 0
    updated_at = _utc_now()
    history_assignment = ""
    history_values: dict[str, Any] = {}
    if current_stage != current_check_stage:
        history_assignment = (
            ", stage_history = list_append(if_not_exists(stage_history, :empty_history), :history)"
        )
        history_values = {
            ":empty_history": [],
            ":history": [_stage_completion(current_check_stage, updated_at)],
        }
    boto3.resource("dynamodb").Table(os.environ["PRODUCER_JOB_TABLE"]).update_item(
        Key={"scenario_key": job["scenario_key"]},
        UpdateExpression=(
            "SET current_stage = :stage, completed_stages = :completed, "
            "unit_cursor = :cursor, unit_total = :total, updated_at = :updated_at"
            + history_assignment
        ),
        ConditionExpression="job_id = :job_id",
        ExpressionAttributeValues={
            ":job_id": job["job_id"],
            ":stage": current_stage,
            ":completed": _completed_stages(checks_state),
            ":cursor": cursor,
            ":total": total,
            ":updated_at": updated_at,
            **history_values,
        },
    )


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _stage_completion(key: str, completed_at: str) -> dict[str, str]:
    return {"key": key, "status": "complete", "completed_at": completed_at}


def _completed_stages(checks_state: dict[str, Any]) -> list[str]:
    stages = ["input", "parse"]
    mapping = (("C1", "continuity"), ("C2", "contradiction"), ("C4", "style"))
    for check, stage in mapping:
        if checks_state.get(check, {}).get("status") == "complete":
            stages.append(stage)
    return stages


def _current_stage(checks_state: dict[str, Any]) -> str:
    completed = set(_completed_stages(checks_state))
    for stage in ("continuity", "contradiction", "style", "report"):
        if stage not in completed:
            return stage
    return "report"
