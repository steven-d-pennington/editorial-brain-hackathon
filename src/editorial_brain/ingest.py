"""Ingest orchestration: script text in, episodic memory out (FR1-FR6).

Deliberately free of AWS and database *plumbing* — it takes an embedder and a repository and calls
them. That is what lets the whole pipeline be tested against fakes with no cloud account, and what
lets the same code run in a Lambda, in `scripts/ingest_local.py`, or in a test.

Claim extraction (FR4) is Sprint 1 and is intentionally absent.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from typing import Any, Sequence

from .chunking import build_segments
from .claims import ClaimExtractor, extract_for_segments
from .config import Config
from .embeddings import Embedder
from .script_parser import ScriptParseError, parse_script

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class IngestResult:
    episode_id: int
    show: str
    title: str
    turns: int
    segments_written: int
    replaced_existing: bool
    script_key: str
    claims_written: int = 0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def ingest_script_text(
    text: str,
    *,
    script_key: str,
    embedder: Embedder,
    repo: Any,
    config: Config,
    claim_extractor: ClaimExtractor | None = None,
) -> IngestResult:
    """Parse, chunk, embed, and store one episode. Safe to re-run (FR5).

    With a `claim_extractor`, also runs the FR4 claim pass and writes claims in the same transaction
    as the segments. Without one, only episodic memory is populated — which is what `--dry-run`,
    the Sprint 0 tests, and any run that wants to skip Bedrock text-model spend use.
    """
    parsed = parse_script(text, source_key=script_key)
    meta = parsed.meta

    segments = build_segments(parsed, config.chunk_max_tokens, config.chunk_overlap_tokens)
    if not segments:
        raise ScriptParseError(f"{script_key}: parsed {len(parsed.turns)} turns but produced no segments")

    if embedder.dim != config.embed_dim:
        # Caught here rather than at the INSERT, where the error would be a driver-level type
        # complaint with no hint about which knob is wrong.
        raise ValueError(
            f"embedder dimension {embedder.dim} does not match configured EMBED_DIM "
            f"{config.embed_dim} (ADR-002)"
        )

    previous = repo.count_segments(meta.episode_id)

    log.info(
        "embedding episode",
        extra={"episode_id": meta.episode_id, "segments": len(segments), "model": config.embed_model_id},
    )
    embeddings: Sequence[Sequence[float]] = embedder.embed_documents([s.content for s in segments])

    pending_claims = _extract_claims(segments, claim_extractor, embedder, meta.episode_id)

    written = repo.replace_episode(meta, script_key, segments, embeddings, pending_claims)

    repo.write_audit(
        actor="ingest",
        action="episode_ingested",
        model=config.embed_model_id,
        detail={
            "episode_id": meta.episode_id,
            "show": meta.show,
            "script_key": script_key,
            "turns": len(parsed.turns),
            "segments": written,
            "claims": len(pending_claims),
            "replaced_existing": previous > 0,
            "previous_segments": previous,
            "chunk_max_tokens": config.chunk_max_tokens,
            "chunk_overlap_tokens": config.chunk_overlap_tokens,
        },
    )

    log.info(
        "episode ingested",
        extra={
            "episode_id": meta.episode_id,
            "segments": written,
            "claims": len(pending_claims),
            "replaced": previous > 0,
        },
    )

    return IngestResult(
        episode_id=meta.episode_id,
        show=meta.show,
        title=meta.title,
        turns=len(parsed.turns),
        segments_written=written,
        replaced_existing=previous > 0,
        script_key=script_key,
        claims_written=len(pending_claims),
    )


def _extract_claims(segments, claim_extractor, embedder, episode_id):
    """Run the FR4 claim pass and embed the results, keyed back to their segments by position."""
    if claim_extractor is None:
        return []

    # Imported here so the module keeps loading in environments that never touch the database.
    from .db import PendingClaim  # noqa: PLC0415

    per_segment = extract_for_segments(claim_extractor, segments)
    flat = [(idx, claim) for idx, claims in enumerate(per_segment) for claim in claims]
    if not flat:
        log.info("no claims extracted", extra={"episode_id": episode_id})
        return []

    # One batched embedding call for the whole episode's claims rather than one per segment: the
    # batch bound in the embedder still applies, and the round-trip count drops by an order of
    # magnitude on a 300-episode backfill.
    claim_vectors = embedder.embed_documents([c.claim_text for _, c in flat])

    return [
        PendingClaim(segment_index=idx, claim=claim, embedding=vector)
        for (idx, claim), vector in zip(flat, claim_vectors)
    ]


def ingest_many(
    scripts: Sequence[tuple[str, str]],
    *,
    embedder: Embedder,
    repo: Any,
    config: Config,
    claim_extractor: ClaimExtractor | None = None,
    stop_on_error: bool = False,
) -> tuple[list[IngestResult], list[dict[str, str]]]:
    """Batch mode (FR6): a loop over single-episode ingest.

    Batch is a thin wrapper on purpose. One episode failing to parse during a 300-episode backfill
    should not discard the 299 that worked, so by default failures are collected and reported rather
    than raised. Each episode is its own transaction, so partial progress is consistent.
    """
    results: list[IngestResult] = []
    failures: list[dict[str, str]] = []

    for key, text in scripts:
        try:
            results.append(
                ingest_script_text(
                    text,
                    script_key=key,
                    embedder=embedder,
                    repo=repo,
                    config=config,
                    claim_extractor=claim_extractor,
                )
            )
        except Exception as exc:  # noqa: BLE001
            log.error("ingest failed for %s: %s", key, exc)
            failures.append({"script_key": key, "error": f"{type(exc).__name__}: {exc}"})
            if stop_on_error:
                raise

    return results, failures
