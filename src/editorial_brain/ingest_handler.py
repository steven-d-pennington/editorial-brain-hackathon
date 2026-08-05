"""Lambda entry point for ingest (S0-08, S0-11).

Event shapes:

    Single episode (FR6):
        {"script_key": "scripts/SAMPLE/1004.md"}

    Batch backfill (FR6):
        {"prefix": "scripts/SAMPLE/"}

    S3 put notification — so new episodes can ingest themselves on upload:
        {"Records": [{"s3": {"object": {"key": "scripts/SAMPLE/1004.md"}}}]}

Returns a summary dict; a batch with any failure returns them under "failures" rather than throwing,
so one malformed script does not fail a 300-episode backfill (see ingest.ingest_many).
"""

from __future__ import annotations

import json
import logging
import os
import urllib.parse
from typing import Any

from .config import Config
from .db import CockroachRepository, connect
from .embeddings import BedrockEmbedder
from .ingest import ingest_many

log = logging.getLogger()
log.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_SECRET_CACHE: dict[str, str] = {}


def _database_url(config: Config) -> str:
    """Resolve the connection string: explicit env var wins, else Secrets Manager.

    Cached across warm invocations — Secrets Manager is billed per call and the value never changes
    within a container's lifetime.
    """
    if config.database_url:
        return config.database_url

    if not config.db_secret_arn:
        raise RuntimeError("neither DATABASE_URL nor DB_SECRET_ARN is set")

    if config.db_secret_arn in _SECRET_CACHE:
        return _SECRET_CACHE[config.db_secret_arn]

    import boto3  # noqa: PLC0415

    raw = boto3.client("secretsmanager").get_secret_value(SecretId=config.db_secret_arn)["SecretString"]
    try:
        url = json.loads(raw)["DATABASE_URL"]
    except (json.JSONDecodeError, KeyError, TypeError):
        url = raw  # tolerate a bare connection string stored without JSON wrapping

    if not url or url.startswith("UNSET"):
        raise RuntimeError(
            "DB secret is unpopulated. Run: make set-db-secret DATABASE_URL='postgresql://...'"
        )

    _SECRET_CACHE[config.db_secret_arn] = url
    return url


def _keys_from_event(event: dict[str, Any], s3: Any, bucket: str) -> list[str]:
    if "script_key" in event:
        return [event["script_key"]]

    if "script_keys" in event:
        return list(event["script_keys"])

    if "Records" in event:
        keys = []
        for record in event["Records"]:
            key = record.get("s3", {}).get("object", {}).get("key")
            if key:
                # S3 notification keys are URL-encoded; "1004%20draft.md" is a real filename.
                keys.append(urllib.parse.unquote_plus(key))
        return keys

    prefix = event.get("prefix", "scripts/")
    keys = []
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            if obj["Key"].endswith((".md", ".txt")):
                keys.append(obj["Key"])
    return sorted(keys)


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    config = Config.from_env()

    bucket = event.get("bucket") or config.scripts_bucket
    if not bucket:
        raise RuntimeError("no bucket: set SCRIPTS_BUCKET or pass 'bucket' in the event")

    import boto3  # noqa: PLC0415

    s3 = boto3.client("s3")
    keys = _keys_from_event(event, s3, bucket)
    if not keys:
        log.warning("no scripts matched the event")
        return {"ingested": 0, "episodes": [], "failures": []}

    log.info("ingesting %d script(s) from s3://%s", len(keys), bucket)

    scripts: list[tuple[str, str]] = []
    failures: list[dict[str, str]] = []
    for key in keys:
        try:
            body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
            scripts.append((key, body.decode("utf-8")))
        except Exception as exc:  # noqa: BLE001
            log.error("could not read s3://%s/%s: %s", bucket, key, exc)
            failures.append({"script_key": key, "error": f"{type(exc).__name__}: {exc}"})

    embedder = BedrockEmbedder(
        model_id=config.embed_model_id,
        dim=config.embed_dim,
        batch_size=config.embed_batch_size,
        region=config.aws_region,
        max_attempts=config.max_retry_attempts,
        base_delay=config.retry_base_delay_s,
        max_delay=config.retry_max_delay_s,
    )

    conn = connect(_database_url(config))
    try:
        repo = CockroachRepository(conn)
        results, ingest_failures = ingest_many(
            scripts, embedder=embedder, repo=repo, config=config
        )
        conn.commit()
    finally:
        conn.close()

    failures.extend(ingest_failures)

    return {
        "ingested": len(results),
        "episodes": [r.as_dict() for r in results],
        "failures": failures,
    }
