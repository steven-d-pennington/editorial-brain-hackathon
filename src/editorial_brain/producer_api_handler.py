"""Authenticated Stage E adapter for one immutable synthetic review scenario.

API Gateway performs JWT authorization. This handler accepts no script text, S3 key, prompt,
model, hash, or configuration from the browser. A DynamoDB conditional write creates one canonical
job per scenario version; the table stream dispatches that job after independently verifying the
pinned S3 object digest.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import time
import uuid
from typing import Any

from .producer_demo import (
    MAX_REQUEST_BYTES,
    SCENARIO_ID,
    SCENARIO_VERSION,
    live_job_projection,
    public_scenario,
    validate_start_request,
)
from .report_api import ApiResponse, SCHEMA_VERSION

log = logging.getLogger()
log.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_JOB_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, f"editorial-brain:{SCENARIO_ID}:{SCENARIO_VERSION}"))
_SCENARIO_KEY = f"{SCENARIO_ID}#{SCENARIO_VERSION}"
_SAFE_ERROR = "review_dispatch_failed"


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    del context
    if event.get("Records"):
        _handle_stream(event["Records"])
        return {"batchItemFailures": []}
    return _http_response(_handle_http(event))


def _handle_http(event: dict[str, Any]) -> ApiResponse:
    method = str(event.get("requestContext", {}).get("http", {}).get("method", "")).upper()
    path = str(event.get("rawPath") or "/").rstrip("/") or "/"

    if path == "/api/demo/scenario" and method == "GET":
        item = _get_job()
        return _ok(
            {
                "scenario": public_scenario(
                    fixture_sha256=_required_env("PINNED_DRAFT_SHA256"),
                    archive_episode_count=int(os.environ.get("ARCHIVE_EPISODE_COUNT", "9")),
                ),
                "job": live_job_projection(item) if item else None,
            }
        )

    if path == "/api/demo/reviews" and method == "POST":
        if os.environ.get("STAGE_E_ENABLED", "false").lower() != "true":
            return _error(503, "launcher_disabled", "The bounded review launcher is disabled.")
        body = _event_body(event)
        content_type = _header(event, "content-type")
        declared_length = _declared_length(event)
        validation = validate_start_request(body, content_type, declared_length)
        if validation is not None:
            return validation
        item, created = _create_or_get_job()
        return ApiResponse(
            202 if created else 200,
            _envelope({"job": live_job_projection(item), "created": created}),
            _headers(),
        )

    prefix = "/api/demo/jobs/"
    if path.startswith(prefix) and method == "GET":
        raw_job_id = path[len(prefix) :]
        try:
            job_id = str(uuid.UUID(raw_job_id))
        except ValueError:
            return _error(400, "invalid_job_id", "job_id must be a UUID.")
        if job_id != _JOB_ID:
            return _error(404, "job_not_found", "Demo job not found.")
        item = _get_job()
        if item is None or item.get("job_id") != job_id:
            return _error(404, "job_not_found", "Demo job not found.")
        return _ok({"job": live_job_projection(item)})

    if path in {"/api/demo/scenario", "/api/demo/reviews"} or path.startswith(prefix):
        return _error(405, "method_not_allowed", "Method not allowed for this demo route.")
    return _error(404, "not_found", "Route not found.")


def _create_or_get_job() -> tuple[dict[str, Any], bool]:
    import boto3  # noqa: PLC0415
    from botocore.exceptions import ClientError  # noqa: PLC0415

    table = boto3.resource("dynamodb").Table(_required_env("PRODUCER_JOB_TABLE"))
    now = int(time.time())
    created_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    item: dict[str, Any] = {
        "scenario_key": _SCENARIO_KEY,
        "job_id": _JOB_ID,
        "scenario_id": SCENARIO_ID,
        "scenario_version": SCENARIO_VERSION,
        "state": "queued",
        "current_stage": "input",
        "completed_stages": [],
        "created_at": created_at,
        "updated_at": created_at,
        "expires_at": now + int(_required_env("JOB_RETENTION_DAYS")) * 86400,
        "dispatch_attempts": 0,
        "review_attempts": 0,
        "unit_cursor": 0,
        "unit_total": 0,
        "model_calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "provider_latency_ms": 0,
        "recovered_retries": 0,
        "reasoning_mode": "standard",
    }
    try:
        table.put_item(Item=item, ConditionExpression="attribute_not_exists(scenario_key)")
        return item, True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
    existing = table.get_item(Key={"scenario_key": _SCENARIO_KEY}, ConsistentRead=True).get("Item")
    if not existing:
        raise RuntimeError("canonical job disappeared after conditional creation")
    return existing, False


def _get_job() -> dict[str, Any] | None:
    import boto3  # noqa: PLC0415

    return (
        boto3.resource("dynamodb")
        .Table(_required_env("PRODUCER_JOB_TABLE"))
        .get_item(Key={"scenario_key": _SCENARIO_KEY}, ConsistentRead=True)
        .get("Item")
    )


def _handle_stream(records: list[dict[str, Any]]) -> None:
    if os.environ.get("STAGE_E_ENABLED", "false").lower() != "true":
        return
    from boto3.dynamodb.types import TypeDeserializer  # noqa: PLC0415

    deserialize = TypeDeserializer().deserialize
    for record in records:
        if record.get("eventName") != "INSERT":
            continue
        image = {
            key: deserialize(value)
            for key, value in record.get("dynamodb", {}).get("NewImage", {}).items()
        }
        if image.get("scenario_key") != _SCENARIO_KEY or image.get("job_id") != _JOB_ID:
            continue
        _dispatch_job()


def _dispatch_job() -> None:
    import boto3  # noqa: PLC0415

    table = boto3.resource("dynamodb").Table(_required_env("PRODUCER_JOB_TABLE"))
    try:
        table.update_item(
            Key={"scenario_key": _SCENARIO_KEY},
            UpdateExpression=(
                "SET #state = :dispatching, current_stage = :input, "
                "dispatch_attempts = dispatch_attempts + :one REMOVE safe_error_code"
            ),
            ConditionExpression=(
                "#state IN (:queued, :failed, :dispatching) "
                "AND dispatch_attempts < :max_attempts AND attribute_not_exists(result_run_id)"
            ),
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={
                ":queued": "queued",
                ":failed": "failed",
                ":dispatching": "dispatching",
                ":input": "input",
                ":one": 1,
                ":max_attempts": 3,
            },
        )
    except Exception as exc:  # noqa: BLE001
        if _is_conditional_failure(exc):
            return
        raise

    try:
        s3 = boto3.client("s3")
        response = s3.get_object(
            Bucket=_required_env("SCRIPTS_BUCKET"),
            Key=_required_env("PINNED_DRAFT_KEY"),
        )
        content = response["Body"].read()
        actual = hashlib.sha256(content).hexdigest()
        if actual != _required_env("PINNED_DRAFT_SHA256"):
            raise RuntimeError("pinned draft digest mismatch")
        version_id = response.get("VersionId")
        if not version_id:
            raise RuntimeError("pinned draft does not have an S3 version id")

        boto3.client("lambda").invoke(
            FunctionName=_required_env("REVIEW_FUNCTION_NAME"),
            InvocationType="Event",
            Payload=json.dumps(
                {
                    "script_key": _required_env("PINNED_DRAFT_KEY"),
                    "script_version_id": version_id,
                    "expected_sha256": actual,
                    "episode_ref": f"1011-stage-e-{SCENARIO_VERSION}",
                    "demo_job": {"scenario_key": _SCENARIO_KEY, "job_id": _JOB_ID},
                },
                separators=(",", ":"),
            ).encode("utf-8"),
        )
        try:
            table.update_item(
                Key={"scenario_key": _SCENARIO_KEY},
                UpdateExpression=(
                    "SET #state = :dispatched, completed_stages = :completed, current_stage = :parse"
                ),
                ConditionExpression="#state = :dispatching",
                ExpressionAttributeNames={"#state": "state"},
                ExpressionAttributeValues={
                    ":dispatching": "dispatching",
                    ":dispatched": "dispatched",
                    ":completed": ["input"],
                    ":parse": "parse",
                },
            )
        except Exception as exc:  # noqa: BLE001
            # The review Lambda can legitimately win this race and advance the job to running.
            if not _is_conditional_failure(exc):
                raise
    except Exception:  # noqa: BLE001
        log.exception("bounded producer job dispatch failed")
        table.update_item(
            Key={"scenario_key": _SCENARIO_KEY},
            UpdateExpression="SET #state = :failed, safe_error_code = :code",
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={":failed": "failed", ":code": _SAFE_ERROR},
        )
        raise


def _event_body(event: dict[str, Any]) -> bytes:
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        return base64.b64decode(raw, validate=True)
    return str(raw).encode("utf-8")


def _declared_length(event: dict[str, Any]) -> int | None:
    value = _header(event, "content-length")
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return MAX_REQUEST_BYTES + 1


def _header(event: dict[str, Any], name: str) -> str | None:
    lowered = name.lower()
    for key, value in (event.get("headers") or {}).items():
        if str(key).lower() == lowered:
            return str(value)
    return None


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"missing required environment variable: {name}")
    return value


def _is_conditional_failure(exc: Exception) -> bool:
    response = getattr(exc, "response", {})
    return response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def _headers() -> dict[str, str]:
    return {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }


def _envelope(data: Any = None, error: Any = None) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "error" if error is not None else "data": error if error is not None else data,
    }


def _ok(data: Any) -> ApiResponse:
    return ApiResponse(200, _envelope(data=data), _headers())


def _error(status: int, code: str, message: str) -> ApiResponse:
    return ApiResponse(status, _envelope(error={"code": code, "message": message}), _headers())


def _http_response(response: ApiResponse) -> dict[str, Any]:
    return {
        "statusCode": response.status,
        "headers": response.headers,
        "body": "" if response.body is None else json.dumps(response.body, separators=(",", ":")),
    }
