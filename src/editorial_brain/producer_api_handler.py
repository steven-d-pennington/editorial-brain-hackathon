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
import secrets
import time
import uuid
from pathlib import Path
from typing import Any

from .producer_demo import (
    MAX_REQUEST_BYTES,
    MAX_CAMPAIGN_EXECUTIONS,
    SCENARIO_ID,
    SCENARIO_VERSION,
    VISITOR_TOKEN_HEADER,
    _public_script,
    _safe_preview,
    live_job_projection,
    normalize_nickname,
    parse_start_request,
    public_scenario,
    valid_visitor_token,
    validate_start_request,
)
from .report_api import ApiResponse, SCHEMA_VERSION

log = logging.getLogger()
log.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_JOB_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, f"editorial-brain:{SCENARIO_ID}:{SCENARIO_VERSION}"))
_SCENARIO_KEY = f"{SCENARIO_ID}#{SCENARIO_VERSION}"
_SAFE_ERROR = "review_dispatch_failed"
_CONTROL_KEY = "CONTROL#stage-f"
_REGISTRY_CACHE: tuple[dict[str, Any], ...] | None = None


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
        if _stage_f_enabled():
            token = _header(event, VISITOR_TOKEN_HEADER) or secrets.token_urlsafe(24)
            if not valid_visitor_token(token):
                return _error(400, "invalid_visitor", "The demo visitor token is invalid.")
            scenario = _assigned_scenario(token)
            item = _get_visitor_job(token)
            return _ok(
                {
                    "scenario": _public_stage_f_scenario(scenario),
                    "job": live_job_projection(item) if item else None,
                    "visitor_token": token,
                    "campaign": _campaign_projection(),
                }
            )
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
        if not _launcher_enabled():
            return _error(503, "launcher_disabled", "The bounded review launcher is disabled.")
        body = _event_body(event)
        content_type = _header(event, "content-type")
        declared_length = _declared_length(event)
        if _stage_f_enabled():
            payload, validation = parse_start_request(body, content_type, declared_length)
            if validation is not None:
                return validation
            token = _header(event, VISITOR_TOKEN_HEADER)
            if not valid_visitor_token(token):
                return _error(400, "invalid_visitor", "A valid demo visitor token is required.")
            assert payload is not None and token is not None
            scenario = _assigned_scenario(token)
            if payload["scenario_id"] != scenario["scenario_id"]:
                return _error(
                    409,
                    "scenario_assignment_mismatch",
                    "The requested scenario does not match this visitor's assignment.",
                )
            try:
                item, created = _create_or_get_campaign_job(
                    token,
                    scenario,
                    normalize_nickname(payload.get("nickname")),
                )
            except _CampaignExhausted:
                return _error(
                    429,
                    "campaign_exhausted",
                    "The bounded live-review campaign has reached its execution limit.",
                )
            return ApiResponse(
                202 if created else 200,
                _envelope(
                    {
                        "job": live_job_projection(item),
                        "created": created,
                        "campaign": _campaign_projection(),
                    }
                ),
                _headers(),
            )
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
        if _stage_f_enabled():
            token = _header(event, VISITOR_TOKEN_HEADER)
            if not valid_visitor_token(token):
                return _error(400, "invalid_visitor", "A valid demo visitor token is required.")
            item = _get_visitor_job(str(token))
            if item is None or item.get("job_id") != job_id:
                return _error(404, "job_not_found", "Demo job not found.")
            return _ok({"job": live_job_projection(item)})
        if job_id != _JOB_ID:
            return _error(404, "job_not_found", "Demo job not found.")
        item = _get_job()
        if item is None or item.get("job_id") != job_id:
            return _error(404, "job_not_found", "Demo job not found.")
        return _ok({"job": live_job_projection(item)})

    if path in {"/api/demo/scenario", "/api/demo/reviews"} or path.startswith(prefix):
        return _error(405, "method_not_allowed", "Method not allowed for this demo route.")
    return _error(404, "not_found", "Route not found.")


class _CampaignExhausted(RuntimeError):
    pass


def _stage_f_enabled() -> bool:
    return os.environ.get("STAGE_F_ENABLED", "false").lower() == "true"


def _launcher_enabled() -> bool:
    return (
        os.environ.get("STAGE_E_ENABLED", "false").lower() == "true"
        or _stage_f_enabled()
    )


def _stage_f_registry() -> tuple[dict[str, Any], ...]:
    global _REGISTRY_CACHE  # noqa: PLW0603
    if _REGISTRY_CACHE is not None:
        return _REGISTRY_CACHE
    manifest_path = Path(
        os.environ.get(
            "STAGE_F_MANIFEST_PATH",
            "sample-corpus/demo/stage-f-scenarios.json",
        )
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = manifest.get("scenarios")
    if not isinstance(entries, list) or len(entries) != 12:
        raise RuntimeError("Stage F registry must contain exactly 12 scenarios")
    draft_dir = Path(os.environ.get("STAGE_F_DRAFT_DIR", ""))
    registry: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        scenario_id = str(entry.get("scenario_id", ""))
        if not scenario_id or scenario_id in seen:
            raise RuntimeError("Stage F scenario IDs must be present and unique")
        seen.add(scenario_id)
        relative = Path(str(entry.get("draft_path", "")))
        source = draft_dir / relative.name if str(draft_dir) else relative
        if not source.is_file():
            source = Path.cwd() / relative
        content = source.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        if digest != entry.get("sha256"):
            raise RuntimeError("Stage F packaged draft digest mismatch")
        registry.append(
            {
                "scenario_id": scenario_id,
                "scenario_version": str(entry["scenario_version"]),
                "title": str(entry["title"]),
                "draft_key": f"drafts/SAMPLE/{relative.name}",
                "draft_sha256": digest,
                "episode_ref": str(entry["result_episode_ref"]),
                "text": content.decode("utf-8"),
            }
        )
    _REGISTRY_CACHE = tuple(registry)
    return _REGISTRY_CACHE


def _assigned_scenario(visitor_token: str) -> dict[str, Any]:
    registry = _stage_f_registry()
    digest = hashlib.sha256(visitor_token.encode("ascii")).digest()
    return registry[int.from_bytes(digest[:8], "big") % len(registry)]


def _public_stage_f_scenario(scenario: dict[str, Any]) -> dict[str, Any]:
    return {
        "scenario_id": scenario["scenario_id"],
        "scenario_version": scenario["scenario_version"],
        "input_mode": "immutable_synthetic_fixture",
        "title": scenario["title"],
        "show": "Synthetic Lens Demo",
        "archive_episode_count": int(os.environ.get("ARCHIVE_EPISODE_COUNT", "9")),
        "checks": ["C1", "C2", "C4"],
        "preview": _safe_preview(scenario["text"]),
        "script": _public_script(scenario["text"]),
        "filename": Path(scenario["draft_key"]).name,
        "fixture_sha256_prefix": scenario["draft_sha256"][:12],
        "editable": False,
    }


def _visitor_key(visitor_token: str) -> str:
    return f"VISITOR#{hashlib.sha256(visitor_token.encode('ascii')).hexdigest()}"


def _campaign_projection() -> dict[str, int | bool]:
    import boto3  # noqa: PLC0415

    item = (
        boto3.resource("dynamodb")
        .Table(_required_env("PRODUCER_JOB_TABLE"))
        .get_item(Key={"scenario_key": _CONTROL_KEY}, ConsistentRead=True)
        .get("Item")
        or {}
    )
    accepted = max(0, int(item.get("accepted_executions") or 0))
    maximum = int(os.environ.get("CAMPAIGN_MAX_EXECUTIONS", str(MAX_CAMPAIGN_EXECUTIONS)))
    return {
        "accepted_executions": accepted,
        "maximum_executions": maximum,
        "remaining_executions": max(0, maximum - accepted),
        "exhausted": accepted >= maximum,
    }


def _get_visitor_job(visitor_token: str) -> dict[str, Any] | None:
    import boto3  # noqa: PLC0415

    table = boto3.resource("dynamodb").Table(_required_env("PRODUCER_JOB_TABLE"))
    visitor = table.get_item(
        Key={"scenario_key": _visitor_key(visitor_token)}, ConsistentRead=True
    ).get("Item")
    if not visitor or not visitor.get("job_key"):
        return None
    return table.get_item(
        Key={"scenario_key": str(visitor["job_key"])}, ConsistentRead=True
    ).get("Item")


def _create_or_get_campaign_job(
    visitor_token: str,
    scenario: dict[str, Any],
    nickname: str | None,
) -> tuple[dict[str, Any], bool]:
    import boto3  # noqa: PLC0415
    from boto3.dynamodb.types import TypeSerializer  # noqa: PLC0415
    from botocore.exceptions import ClientError  # noqa: PLC0415

    existing = _get_visitor_job(visitor_token)
    if existing is not None:
        return existing, False
    maximum = int(os.environ.get("CAMPAIGN_MAX_EXECUTIONS", str(MAX_CAMPAIGN_EXECUTIONS)))
    if not 1 <= maximum <= MAX_CAMPAIGN_EXECUTIONS:
        raise RuntimeError("CAMPAIGN_MAX_EXECUTIONS must be between 1 and 30")
    now = int(time.time())
    created_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    retention = int(_required_env("JOB_RETENTION_DAYS")) * 86400
    visitor_key = _visitor_key(visitor_token)
    job_id = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            (
                f"editorial-brain:stage-f:{scenario['scenario_id']}:"
                f"{scenario['scenario_version']}:{visitor_token}"
            ),
        )
    )
    job_key = f"JOB#{job_id}"
    visitor_item: dict[str, Any] = {
        "scenario_key": visitor_key,
        "record_type": "visitor",
        "job_key": job_key,
        "job_id": job_id,
        "scenario_id": scenario["scenario_id"],
        "created_at": created_at,
        "expires_at": now + retention,
    }
    if nickname is not None:
        visitor_item["private_nickname"] = nickname
    job_item: dict[str, Any] = {
        "scenario_key": job_key,
        "record_type": "job",
        "job_id": job_id,
        "scenario_id": scenario["scenario_id"],
        "scenario_version": scenario["scenario_version"],
        "draft_key": scenario["draft_key"],
        "draft_sha256": scenario["draft_sha256"],
        "episode_ref": f"{scenario['episode_ref']}-stage-f-{job_id[:8]}",
        "state": "queued",
        "current_stage": "input",
        "completed_stages": [],
        "stage_history": [],
        "created_at": created_at,
        "updated_at": created_at,
        "expires_at": now + retention,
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
    serializer = TypeSerializer()
    encode = lambda value: {key: serializer.serialize(item) for key, item in value.items()}
    table_name = _required_env("PRODUCER_JOB_TABLE")
    try:
        boto3.client("dynamodb").transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": table_name,
                        "Key": encode({"scenario_key": _CONTROL_KEY}),
                        "UpdateExpression": (
                            "SET maximum_executions = :max, updated_at = :updated "
                            "ADD accepted_executions :one"
                        ),
                        "ConditionExpression": (
                            "attribute_not_exists(accepted_executions) OR accepted_executions < :max"
                        ),
                        "ExpressionAttributeValues": encode(
                            {":max": maximum, ":updated": created_at, ":one": 1}
                        ),
                    }
                },
                {
                    "Put": {
                        "TableName": table_name,
                        "Item": encode(visitor_item),
                        "ConditionExpression": "attribute_not_exists(scenario_key)",
                    }
                },
                {
                    "Put": {
                        "TableName": table_name,
                        "Item": encode(job_item),
                        "ConditionExpression": "attribute_not_exists(scenario_key)",
                    }
                },
            ]
        )
        return job_item, True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "TransactionCanceledException":
            raise
    existing = _get_visitor_job(visitor_token)
    if existing is not None:
        return existing, False
    if _campaign_projection()["exhausted"]:
        raise _CampaignExhausted
    raise RuntimeError("Stage F transaction was cancelled without a durable visitor job")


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
        "stage_history": [],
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
    if not _launcher_enabled():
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
        if _stage_f_enabled():
            if image.get("record_type") != "job" or not str(image.get("scenario_key", "")).startswith("JOB#"):
                continue
            _dispatch_job(image)
        else:
            if image.get("scenario_key") != _SCENARIO_KEY or image.get("job_id") != _JOB_ID:
                continue
            _dispatch_job()


def _dispatch_job(job: dict[str, Any] | None = None) -> None:
    import boto3  # noqa: PLC0415

    table = boto3.resource("dynamodb").Table(_required_env("PRODUCER_JOB_TABLE"))
    scenario_key = str(job["scenario_key"]) if job is not None else _SCENARIO_KEY
    job_id = str(job["job_id"]) if job is not None else _JOB_ID
    draft_key = str(job["draft_key"]) if job is not None else _required_env("PINNED_DRAFT_KEY")
    draft_sha256 = (
        str(job["draft_sha256"]) if job is not None else _required_env("PINNED_DRAFT_SHA256")
    )
    episode_ref = (
        str(job["episode_ref"])
        if job is not None
        else f"1011-stage-e-{SCENARIO_VERSION}"
    )
    try:
        table.update_item(
            Key={"scenario_key": scenario_key},
            UpdateExpression=(
                "SET #state = :dispatching, current_stage = :input, "
                "dispatch_attempts = dispatch_attempts + :one REMOVE safe_error_code"
            ),
            ConditionExpression=(
                "#state IN (:queued, :failed, :dispatching) "
                "AND job_id = :job_id AND dispatch_attempts < :max_attempts "
                "AND attribute_not_exists(result_run_id)"
            ),
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={
                ":queued": "queued",
                ":failed": "failed",
                ":dispatching": "dispatching",
                ":input": "input",
                ":one": 1,
                ":max_attempts": 3,
                ":job_id": job_id,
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
            Key=draft_key,
        )
        content = response["Body"].read()
        actual = hashlib.sha256(content).hexdigest()
        if actual != draft_sha256:
            raise RuntimeError("pinned draft digest mismatch")
        version_id = response.get("VersionId")
        if not version_id:
            raise RuntimeError("pinned draft does not have an S3 version id")

        boto3.client("lambda").invoke(
            FunctionName=_required_env("REVIEW_FUNCTION_NAME"),
            InvocationType="Event",
            Payload=json.dumps(
                {
                    "script_key": draft_key,
                    "script_version_id": version_id,
                    "expected_sha256": actual,
                    "episode_ref": episode_ref,
                    "demo_job": {
                        "scenario_key": scenario_key,
                        "job_id": job_id,
                        "scenario_id": (
                            str(job["scenario_id"]) if job is not None else SCENARIO_ID
                        ),
                        "scenario_version": (
                            str(job["scenario_version"]) if job is not None else SCENARIO_VERSION
                        ),
                    },
                },
                separators=(",", ":"),
            ).encode("utf-8"),
        )
        try:
            table.update_item(
                Key={"scenario_key": scenario_key},
                UpdateExpression=(
                    "SET #state = :dispatched, completed_stages = :completed, "
                    "current_stage = :parse, updated_at = :updated, "
                    "stage_history = list_append(if_not_exists(stage_history, :empty), :history)"
                ),
                ConditionExpression="#state = :dispatching",
                ExpressionAttributeNames={"#state": "state"},
                ExpressionAttributeValues={
                    ":dispatching": "dispatching",
                    ":dispatched": "dispatched",
                    ":completed": ["input"],
                    ":parse": "parse",
                    ":updated": _utc_now(),
                    ":empty": [],
                    ":history": [_stage_completion("input")],
                },
            )
        except Exception as exc:  # noqa: BLE001
            # The review Lambda can legitimately win this race and advance the job to running.
            if not _is_conditional_failure(exc):
                raise
    except Exception:  # noqa: BLE001
        log.exception("bounded producer job dispatch failed")
        table.update_item(
            Key={"scenario_key": scenario_key},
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


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _stage_completion(key: str) -> dict[str, str]:
    return {"key": key, "status": "complete", "completed_at": _utc_now()}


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
