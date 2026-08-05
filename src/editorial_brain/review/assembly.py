"""Wiring: build a fully configured review agent from config.

Kept separate from the runner so the runner stays testable with fakes and has no opinion about
Bedrock. Both the Lambda handler and the local CLI build their agent here, so what runs on a laptop
is what runs in production.
"""

from __future__ import annotations

from typing import Any, Callable

from ..claims import LLMClaimExtractor
from ..config import Config
from ..embeddings import BedrockEmbedder
from ..llm import BedrockLLM
from .contradiction import ContradictionCheck
from .continuity import ContinuityCheck
from .runner import AuditSink, ReviewRunner
from .style import StyleCheck


def build_embedder(config: Config) -> BedrockEmbedder:
    return BedrockEmbedder(
        model_id=config.embed_model_id,
        dim=config.embed_dim,
        batch_size=config.embed_batch_size,
        region=config.aws_region,
        max_attempts=config.max_retry_attempts,
        base_delay=config.retry_base_delay_s,
        max_delay=config.retry_max_delay_s,
    )


def build_claim_extractor(config: Config, audit: Any = None) -> LLMClaimExtractor:
    """The extractor used by ingest (FR4) and by check C2 on draft segments."""
    llm = BedrockLLM(
        model_id=config.extraction_model_id,
        region=config.aws_region,
        max_attempts=config.max_retry_attempts,
        base_delay=config.retry_base_delay_s,
        max_delay=config.retry_max_delay_s,
        audit=audit,
    )
    return LLMClaimExtractor(
        llm, max_claims=config.max_claims_per_segment, min_tokens=config.claim_min_tokens
    )


def build_review_runner(
    repo: Any,
    config: Config,
    *,
    embedder: Any = None,
    remaining_ms: Callable[[], float] | None = None,
    audit_observer: Callable[[dict[str, Any]], None] | None = None,
    progress_sink: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[ReviewRunner, AuditSink]:
    """Assemble the C1/C2/C4 review agent.

    C3 (character consistency) is Sprint 2 and the first scope valve (PRD §11); it would be appended
    to `checks` here and would need no other change.

    Style rules are read once, here, rather than per segment — they are small, and a rule set that
    changed mid-run would make the report unexplainable.
    """
    audit_sink = AuditSink(repo, observer=audit_observer)
    embedder = embedder or build_embedder(config)

    adjudication_llm = BedrockLLM(
        model_id=config.adjudication_model_id,
        region=config.aws_region,
        max_attempts=config.max_retry_attempts,
        base_delay=config.retry_base_delay_s,
        max_delay=config.retry_max_delay_s,
        audit=audit_sink,
    )

    checks = [
        ContinuityCheck(
            threshold=config.c1_similarity_threshold,
            top_k=config.c1_top_k,
            min_tokens=config.c1_min_tokens,
        ),
        ContradictionCheck(
            extractor=build_claim_extractor(config, audit=audit_sink),
            llm=adjudication_llm,
            threshold=config.c2_similarity_threshold,
            top_k=config.c2_top_k,
        ),
        StyleCheck(repo.get_style_rules()),
    ]

    runner = ReviewRunner(
        repo=repo,
        embedder=embedder,
        config=config,
        checks=checks,
        remaining_ms=remaining_ms,
        audit_sink=audit_sink,
        progress_sink=progress_sink,
    )
    return runner, audit_sink
