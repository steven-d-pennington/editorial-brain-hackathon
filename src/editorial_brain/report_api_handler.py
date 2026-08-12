"""Future Lambda Function URL adapter for the read-only report API.

This module defines the deployment boundary but does not create or deploy any AWS resource. The
handler accepts API Gateway/Function URL payload v2 events and delegates all routing/redaction to
``ReportApi``. CORS is emitted only for the explicitly configured UI origin.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from typing import Any

from .config import Config
from .db import connect
from .ingest_handler import _database_url
from .producer_demo import (
    MAX_CAMPAIGN_EXECUTIONS,
    SCENARIO_ID,
    SCENARIO_VERSION,
    STAGE_F_SCENARIO_IDS,
    STAGE_F_SCENARIO_VERSION,
)
from .report_api import ApiResponse, CockroachReportSource, EmptyReportSource, ReportApi

log = logging.getLogger()
MAX_CAMPAIGN_PUBLIC_RUNS = MAX_CAMPAIGN_EXECUTIONS + 1


def _request_from_event(event: dict[str, Any]) -> tuple[str, str]:
    request = event.get("requestContext", {}).get("http", {})
    method = request.get("method") or event.get("httpMethod") or "GET"
    target = event.get("rawPath") or event.get("path") or "/"
    query = event.get("rawQueryString")
    if query:
        target = f"{target}?{query}"
    return str(method), str(target)


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    del context
    method, target = _request_from_event(event)
    if method.upper() == "OPTIONS":
        response = ApiResponse(
            204,
            None,
            {
                "Content-Type": "application/json; charset=utf-8",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
    elif not (public_run_ids := _public_run_ids()):
        # Fail closed before resolving a secret or opening a database connection. A missing demo
        # allowlist should expose nothing and cost nothing beyond the Lambda request itself.
        response = ReportApi(EmptyReportSource()).handle(method, target)
    else:
        config = Config.from_env()
        conn = connect(_database_url(config))
        try:
            response = ReportApi(
                CockroachReportSource(conn, allowed_run_ids=public_run_ids)
            ).handle(method, target)
        finally:
            conn.close()

    headers = dict(response.headers)
    ui_origin = os.environ.get("REPORT_UI_ORIGIN")
    request_origin = _header(event, "origin")
    if ui_origin and request_origin == ui_origin:
        headers.update(
            {
                "Access-Control-Allow-Origin": ui_origin,
                "Access-Control-Allow-Methods": "GET, OPTIONS",
                "Access-Control-Allow-Headers": "Accept, Content-Type",
                "Vary": "Origin",
            }
        )

    return {
        "statusCode": response.status,
        "headers": headers,
        "body": "" if response.body is None else json.dumps(response.body, separators=(",", ":")),
        "isBase64Encoded": False,
    }


def _header(event: dict[str, Any], name: str) -> str | None:
    return next(
        (str(value) for key, value in (event.get("headers") or {}).items() if key.lower() == name.lower()),
        None,
    )


def _public_run_ids() -> list[str]:
    """Return frozen examples plus trusted completed Stage E/F campaign runs."""
    fallback = [
        value.strip()
        for value in os.environ.get("REPORT_PUBLIC_RUN_IDS", "").split(",")
        if value.strip()
    ]
    table_name = os.environ.get("REPORT_PRODUCER_JOBS_TABLE", "").strip()
    if not table_name:
        return fallback

    promoted: list[tuple[str, str]] = []
    try:
        import boto3  # noqa: PLC0415

        table = boto3.resource("dynamodb").Table(table_name)
        legacy = table.get_item(
                Key={"scenario_key": f"{SCENARIO_ID}#{SCENARIO_VERSION}"},
                ConsistentRead=True,
                ProjectionExpression="#state, result_run_id",
                ExpressionAttributeNames={"#state": "state"},
            ).get("Item")
        if legacy and legacy.get("state") == "complete":
            promoted.append(("", str(uuid.UUID(str(legacy["result_run_id"])))))
    except (KeyError, TypeError, ValueError):
        log.warning("trusted producer result is incomplete; using the frozen fallback")
    except Exception:  # noqa: BLE001 - availability-safe fallback for the anonymous report
        log.warning("trusted producer result lookup failed; using the frozen fallback")
    try:
        import boto3  # noqa: PLC0415

        table = boto3.resource("dynamodb").Table(table_name)
        response = table.scan(
            ProjectionExpression=(
                "#state, result_run_id, record_type, updated_at, scenario_key, job_id, "
                "scenario_id, scenario_version"
            ),
            ExpressionAttributeNames={"#state": "state"},
            FilterExpression="record_type = :job AND #state = :complete",
            ExpressionAttributeValues={":job": "job", ":complete": "complete"},
        )
        for item in response.get("Items") or ():
            trusted = _trusted_stage_f_result(item)
            if trusted is not None:
                promoted.append(trusted)
    except (KeyError, TypeError, ValueError):
        log.warning("trusted campaign result is incomplete; preserving other allowlisted runs")
    except Exception:  # noqa: BLE001
        log.warning("trusted campaign result lookup failed; preserving other allowlisted runs")
    ordered: list[str] = []
    for _, run_id in sorted(promoted, key=lambda pair: pair[0], reverse=True)[
        :MAX_CAMPAIGN_PUBLIC_RUNS
    ]:
        if run_id not in ordered:
            ordered.append(run_id)
    for run_id in fallback:
        if run_id not in ordered:
            ordered.append(run_id)
    return ordered


def _trusted_stage_f_result(item: dict[str, Any]) -> tuple[str, str] | None:
    """Return a completed synthetic campaign result only after validating its control identity."""
    try:
        job_id = str(uuid.UUID(str(item["job_id"])))
        result_run_id = str(uuid.UUID(str(item["result_run_id"])))
    except (KeyError, TypeError, ValueError):
        return None
    if (
        item.get("record_type") != "job"
        or item.get("state") != "complete"
        or item.get("scenario_key") != f"JOB#{job_id}"
        or item.get("scenario_id") not in STAGE_F_SCENARIO_IDS
        or item.get("scenario_version") != STAGE_F_SCENARIO_VERSION
    ):
        return None
    return str(item.get("updated_at") or ""), result_run_id
