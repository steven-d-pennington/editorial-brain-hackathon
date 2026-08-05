"""Claim extraction (S1-04, FR4).

Turns a segment of speech into discrete, checkable claims with entities and stance. These become the
semantic memory that check C2 searches: continuity (C1) asks "have we said this before?", while
contradiction (C2) asks "does this conflict with something we asserted?" — and the second question
needs claims, not passages, because a segment usually contains several assertions and only one of
them is the one being contradicted.

Parsing is deliberately forgiving about *shape* and strict about *content*: a model that returns
`{"claims": [...]}` instead of a bare array is accommodated, but a claim with an unrecognized stance
or empty text is dropped rather than guessed at. A fabricated claim in semantic memory produces
confident, wrong findings later.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Protocol, Sequence

from .chunking import estimate_tokens
from .llm import LLM, LLMError
from .prompts import CLAIM_EXTRACTION_SYSTEM, CLAIM_EXTRACTION_USER

log = logging.getLogger(__name__)

VALID_STANCES = frozenset({"asserted", "speculated", "retracted"})
DEFAULT_STANCE = "asserted"


@dataclass(frozen=True)
class ExtractedClaim:
    claim_text: str
    entities: list[str] = field(default_factory=list)
    stance: str = DEFAULT_STANCE

    def as_dict(self) -> dict[str, Any]:
        return {"claim_text": self.claim_text, "entities": list(self.entities), "stance": self.stance}


class ClaimExtractor(Protocol):
    def extract(self, content: str, speaker: str) -> list[ExtractedClaim]: ...


def parse_claims(payload: Any, max_claims: int) -> list[ExtractedClaim]:
    """Coerce a model response into claims, dropping anything unusable.

    Accepts a bare array or a dict wrapping one under a plausible key — both shapes occur in
    practice, and failing the whole segment because the model added a wrapper would lose real claims.
    """
    if isinstance(payload, dict):
        for key in ("claims", "results", "items"):
            if isinstance(payload.get(key), list):
                payload = payload[key]
                break
        else:
            payload = [payload] if "claim_text" in payload else []

    if not isinstance(payload, list):
        raise LLMError(f"expected a JSON array of claims, got {type(payload).__name__}")

    claims: list[ExtractedClaim] = []
    for item in payload:
        if not isinstance(item, dict):
            continue

        text = str(item.get("claim_text") or "").strip()
        if not text:
            continue

        stance = str(item.get("stance") or DEFAULT_STANCE).strip().lower()
        if stance not in VALID_STANCES:
            log.warning("dropping claim with unrecognized stance %r: %.60s", stance, text)
            continue

        raw_entities = item.get("entities") or []
        if isinstance(raw_entities, str):
            raw_entities = [raw_entities]
        entities = [str(e).strip() for e in raw_entities if str(e).strip()][:12]

        claims.append(ExtractedClaim(claim_text=text, entities=entities, stance=stance))
        if len(claims) >= max_claims:
            break

    return claims


class LLMClaimExtractor:
    """Extracts claims via a Bedrock Claude model."""

    def __init__(self, llm: LLM, *, max_claims: int = 5, min_tokens: int = 15) -> None:
        self.llm = llm
        self.max_claims = max_claims
        # Below this, a segment is banter ("That's the thing I keep coming back to") and an
        # extraction call is spent to be told there are no claims. At ~120 segments per episode
        # across a 300-episode backfill, that filter is most of the bill.
        self.min_tokens = min_tokens

    def extract(self, content: str, speaker: str) -> list[ExtractedClaim]:
        if estimate_tokens(content) < self.min_tokens:
            return []

        payload, _response = self.llm.complete_json(
            CLAIM_EXTRACTION_USER.format(speaker=speaker, content=content),
            system=CLAIM_EXTRACTION_SYSTEM.format(max_claims=self.max_claims),
            max_tokens=1024,
            action="claim_extraction",
        )
        return parse_claims(payload, self.max_claims)


def extract_for_segments(
    extractor: ClaimExtractor,
    segments: Sequence[Any],
    *,
    on_error: str = "skip",
) -> list[list[ExtractedClaim]]:
    """Extract claims for each segment, returning a list parallel to `segments`.

    A model failure on one segment yields an empty claim list for it rather than sinking the whole
    episode — during a 300-episode backfill, one bad response should not cost the other 299. The
    segment and its embedding are still written, so C1 continuity keeps working for it and a later
    re-ingest can fill in the claims.
    """
    out: list[list[ExtractedClaim]] = []
    for segment in segments:
        try:
            out.append(extractor.extract(segment.content, segment.speaker))
        except Exception as exc:  # noqa: BLE001
            if on_error == "raise":
                raise
            log.warning("claim extraction failed for seq=%s: %s", segment.seq, exc)
            out.append([])
    return out
