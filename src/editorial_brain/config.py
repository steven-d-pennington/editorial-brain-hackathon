"""Configuration, read from environment variables with defaults.

Everything tunable lives here rather than being inlined at the call site — FR2 requires chunking
parameters to be configurable, and ADR-002 requires the embedding model to be swappable by config.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc


def _bool_env(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


class ConfigError(Exception):
    """Raised when configuration is missing or internally inconsistent."""


@dataclass(frozen=True)
class Config:
    """Runtime configuration for ingest."""

    # --- Bedrock / embeddings (ADR-002) ---
    embed_model_id: str = "amazon.titan-embed-text-v2:0"
    embed_dim: int = 1024
    embed_batch_size: int = 16
    aws_region: str | None = None

    # --- Chunking (FR2) ---
    chunk_max_tokens: int = 512
    chunk_overlap_tokens: int = 64

    # --- Text models (PRD §7: Haiku-class for volume, Sonnet-class for synthesis) ---
    # VERIFY THESE FOR YOUR ACCOUNT AND REGION before deploying. Bedrock model availability and
    # whether a model is reachable directly or only via a cross-region inference profile both vary
    # by account. `make check-models` lists what this account can actually invoke.
    extraction_model_id: str = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    adjudication_model_id: str = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    synthesis_model_id: str = "us.anthropic.claude-sonnet-5"

    # --- Claim extraction (FR4) ---
    extract_claims: bool = True
    max_claims_per_segment: int = 5
    claim_min_tokens: int = 15

    # --- Review thresholds (ADR-004) ---
    c1_similarity_threshold: float = 0.60
    c1_top_k: int = 5
    c1_min_tokens: int = 25
    c2_similarity_threshold: float = 0.36
    c2_top_k: int = 5

    # --- Review runtime (ADR-003) ---
    # Margin left before the Lambda deadline. A unit of work is one segment: an embedding call plus
    # a vector search plus up to c2_top_k adjudications. 60s is comfortably more than that, and the
    # cost of parking early is one extra invocation, versus losing an uncommitted unit.
    time_budget_margin_ms: int = 60_000

    # --- Storage ---
    scripts_bucket: str | None = None
    db_secret_arn: str | None = None
    database_url: str | None = None

    # --- Retry / resilience (PRD §9) ---
    max_retry_attempts: int = 6
    retry_base_delay_s: float = 0.5
    retry_max_delay_s: float = 20.0

    log_level: str = "INFO"

    @classmethod
    def from_env(cls) -> "Config":
        cfg = cls(
            embed_model_id=os.environ.get("BEDROCK_EMBED_MODEL_ID", cls.embed_model_id),
            embed_dim=_int_env("EMBED_DIM", cls.embed_dim),
            embed_batch_size=_int_env("EMBED_BATCH_SIZE", cls.embed_batch_size),
            aws_region=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION"),
            chunk_max_tokens=_int_env("CHUNK_MAX_TOKENS", cls.chunk_max_tokens),
            chunk_overlap_tokens=_int_env("CHUNK_OVERLAP_TOKENS", cls.chunk_overlap_tokens),
            scripts_bucket=os.environ.get("SCRIPTS_BUCKET"),
            db_secret_arn=os.environ.get("DB_SECRET_ARN"),
            database_url=os.environ.get("DATABASE_URL"),
            max_retry_attempts=_int_env("MAX_RETRY_ATTEMPTS", cls.max_retry_attempts),
            log_level=os.environ.get("LOG_LEVEL", cls.log_level),
            extraction_model_id=os.environ.get("BEDROCK_EXTRACTION_MODEL_ID", cls.extraction_model_id),
            adjudication_model_id=os.environ.get("BEDROCK_ADJUDICATION_MODEL_ID", cls.adjudication_model_id),
            synthesis_model_id=os.environ.get("BEDROCK_SYNTHESIS_MODEL_ID", cls.synthesis_model_id),
            extract_claims=_bool_env("EXTRACT_CLAIMS", cls.extract_claims),
            max_claims_per_segment=_int_env("MAX_CLAIMS_PER_SEGMENT", cls.max_claims_per_segment),
            claim_min_tokens=_int_env("CLAIM_MIN_TOKENS", cls.claim_min_tokens),
            c1_similarity_threshold=_float_env("C1_SIMILARITY_THRESHOLD", cls.c1_similarity_threshold),
            c1_top_k=_int_env("C1_TOP_K", cls.c1_top_k),
            c1_min_tokens=_int_env("C1_MIN_TOKENS", cls.c1_min_tokens),
            c2_similarity_threshold=_float_env("C2_SIMILARITY_THRESHOLD", cls.c2_similarity_threshold),
            c2_top_k=_int_env("C2_TOP_K", cls.c2_top_k),
            time_budget_margin_ms=_int_env("TIME_BUDGET_MARGIN_MS", cls.time_budget_margin_ms),
        )
        cfg.validate()
        return cfg

    def validate(self) -> None:
        """Fail loudly on nonsense rather than producing a subtly broken corpus."""
        if self.chunk_overlap_tokens >= self.chunk_max_tokens:
            raise ConfigError(
                f"CHUNK_OVERLAP_TOKENS ({self.chunk_overlap_tokens}) must be less than "
                f"CHUNK_MAX_TOKENS ({self.chunk_max_tokens}); equal or greater would never advance."
            )
        if self.chunk_max_tokens <= 0:
            raise ConfigError("CHUNK_MAX_TOKENS must be positive")
        if self.chunk_overlap_tokens < 0:
            raise ConfigError("CHUNK_OVERLAP_TOKENS must not be negative")
        if self.embed_dim <= 0:
            raise ConfigError("EMBED_DIM must be positive")
        if self.embed_batch_size <= 0:
            raise ConfigError("EMBED_BATCH_SIZE must be positive")
        for name, value in (
            ("C1_SIMILARITY_THRESHOLD", self.c1_similarity_threshold),
            ("C2_SIMILARITY_THRESHOLD", self.c2_similarity_threshold),
        ):
            if not -1.0 <= value <= 1.0:
                raise ConfigError(f"{name} is a cosine similarity and must be in [-1, 1], got {value}")
        if self.c1_top_k <= 0 or self.c2_top_k <= 0:
            raise ConfigError("C1_TOP_K and C2_TOP_K must be positive")
        if self.c2_top_k < 3:
            # ADR-004: the planted audit contradiction needs two prior sources retrieved (the
            # position in 1002 and the position change in 1007). Below 3 the check reaches a
            # defensible but wrong verdict, which is worse than a miss.
            raise ConfigError("C2_TOP_K must be at least 3 (ADR-004)")
        if self.max_claims_per_segment <= 0:
            raise ConfigError("MAX_CLAIMS_PER_SEGMENT must be positive")
