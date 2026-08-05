"""C2 — Contradiction (FR8-C2).

Two stages, and the split matters. Vector search over semantic memory is a *topic filter*: it finds
prior claims about the same subject. An LLM then adjudicates whether the pair actually conflicts.

Retrieval alone cannot do this job. "The obligations take effect in August 2026" and "the obligations
take effect in 2027" are near-identical as text and opposite as claims; similarity ranks them
together but cannot tell you which relation holds. That is why C2's retrieval threshold sits well
below C1's (ADR-004) — it is casting a wide net for the adjudicator, not deciding anything.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from ..llm import LLMError
from ..prompts import (
    ADJUDICATION_SYSTEM,
    COLLECTIVE_HISTORY_ADJUDICATION_SYSTEM,
    build_adjudication_user,
    build_collective_history_user,
)
from .findings import Finding, excerpt

log = logging.getLogger(__name__)

VERDICT_CONTRADICTION = "contradiction"
VALID_VERDICTS = frozenset({VERDICT_CONTRADICTION, "consistent", "unrelated"})
COLLECTIVE_HISTORY_TOP_K = 10

_COLLECTIVE_SCOPE = re.compile(
    r"\b(?:on this show|the show|our panel|our editorial position|we(?:'ve| have) always|we never)\b",
    re.IGNORECASE,
)
_UNIVERSAL_HISTORY = re.compile(r"\b(?:always|never)\b", re.IGNORECASE)
_COLLECTIVE_QUERY_PREFIXES = (
    re.compile(r"^\s*on this show,?\s*", re.IGNORECASE),
    re.compile(
        r"^\s*we(?:'ve| have) always said(?:\s+on this show)?(?:\s+that)?\s+",
        re.IGNORECASE,
    ),
    re.compile(r"^\s*the show has always said(?:\s+that)?\s+", re.IGNORECASE),
    re.compile(r"^\s*our panel (?:has )?(?:always )?(?:agreed|said)(?:\s+that)?\s+", re.IGNORECASE),
)


def _is_collective_history_claim(claim_text: str) -> bool:
    """Return whether a claim makes a universal assertion about the collective show record."""

    return bool(_COLLECTIVE_SCOPE.search(claim_text) and _UNIVERSAL_HISTORY.search(claim_text))


def _is_collective_scope_claim(claim_text: str) -> bool:
    """Return whether attribution is collective without assuming it is historically universal."""

    return bool(_COLLECTIVE_SCOPE.search(claim_text))


def _retrieval_query_text(claim_text: str) -> str:
    """Remove only collective scope boilerplate from the semantic retrieval query.

    The full claim remains untouched for adjudication and evidence. Scope phrases such as "we have
    always said" are crucial to the verdict but dilute the topic vector, so collective-history
    claims search by their atomic proposition while retaining the original text for the model.
    """

    text = claim_text
    if not _is_collective_scope_claim(text):
        return text
    for pattern in _COLLECTIVE_QUERY_PREFIXES:
        text = pattern.sub("", text, count=1)
    return text.strip() or claim_text


def parse_verdict(payload: Any) -> tuple[str, float, str]:
    """Coerce an adjudication response into (verdict, confidence, reason).

    An unrecognized verdict is treated as `unrelated` rather than guessed at: the failure mode of
    guessing is a fabricated contradiction in a report the editor is meant to trust.
    """
    if not isinstance(payload, dict):
        raise LLMError(f"adjudication returned {type(payload).__name__}, expected an object")

    verdict = str(payload.get("verdict", "")).strip().lower()
    if verdict not in VALID_VERDICTS:
        log.warning("unrecognized adjudication verdict %r; treating as unrelated", verdict)
        return "unrelated", 0.0, str(payload.get("reason", ""))

    try:
        confidence = float(payload.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0

    return verdict, max(0.0, min(1.0, confidence)), str(payload.get("reason", "")).strip()


class ContradictionCheck:
    """Flags draft claims that conflict with claims the show has already made."""

    key = "C2"

    def __init__(self, extractor: Any, llm: Any, threshold: float, top_k: int) -> None:
        self.extractor = extractor
        self.llm = llm
        self.threshold = threshold
        self.top_k = top_k

    def unit_count(self, ctx: Any) -> int:
        return len(ctx.draft_segments)

    def run_unit(self, ctx: Any, index: int) -> list[Finding]:
        segment = ctx.draft_segments[index]

        try:
            claims = self.extractor.extract(segment.content, segment.speaker)
        except Exception as exc:  # noqa: BLE001
            # One unparseable extraction should not abort a review. The segment is skipped and the
            # cursor still advances, so a resume does not retry it forever.
            log.warning("claim extraction failed at seq=%s: %s", segment.seq, exc)
            return []

        findings: list[Finding] = []
        for claim in claims:
            if claim.stance == "retracted":
                # A claim the draft itself walks back is not the show contradicting itself.
                continue
            findings.extend(self._adjudicate_claim(ctx, segment, claim))
        return findings

    def _adjudicate_claim(self, ctx: Any, segment: Any, claim: Any) -> list[Finding]:
        collective_history = _is_collective_history_claim(claim.claim_text)
        vector = ctx.embedder.embed_query(_retrieval_query_text(claim.claim_text))
        retrieval_limit = (
            max(self.top_k, COLLECTIVE_HISTORY_TOP_K) if collective_history else self.top_k
        )
        retrieved = ctx.repo.search_claims(vector, limit=retrieval_limit)
        # A universal claim about the show's history needs the best bounded counterexamples even
        # when opposite stances are not close in embedding space. Widen only this rare claim type to
        # a fixed ten candidates and skip the ordinary cutoff; one real counterexample can refute
        # "always". Ordinary claims retain the configured top-k and threshold.
        candidates = (
            retrieved
            if collective_history
            else [hit for hit in retrieved if hit.similarity >= self.threshold]
        )
        if not candidates:
            return []

        # One finding per draft claim, carrying every prior claim that contradicts it — the same
        # shape C1 uses. Emitting a finding per contradicting source would make the report repeat
        # the draft passage N times, and the editor has one thing to fix, not N.
        conflicts = (
            self._adjudicate_collective(segment, claim, candidates)
            if collective_history
            else self._adjudicate_individual(segment, claim, candidates)
        )

        if not conflicts:
            return []

        findings = [
            Finding(
                check=self.key,
                severity="error",
                draft_excerpt=excerpt(segment.content),
                message=_message(claim, conflicts),
                draft_seq=segment.seq,
                citations=[
                    {
                        "episode_id": hit.episode_id,
                        "episode_title": hit.episode_title,
                        "segment_id": hit.segment_id,
                        "claim_id": hit.claim_id,
                        "speaker": hit.speaker,
                        "similarity": round(hit.similarity, 4),
                        "prior_claim": hit.claim_text,
                        "draft_claim": claim.claim_text,
                        "stance": hit.stance,
                        "adjudication_confidence": round(confidence, 3),
                    }
                    for hit, confidence, _reason in conflicts
                ],
            )
        ]
        return findings

    def _adjudicate_individual(
        self, segment: Any, claim: Any, candidates: list[Any]
    ) -> list[tuple[Any, float, str]]:
        conflicts: list[tuple[Any, float, str]] = []
        for hit in candidates:
            try:
                payload, _ = self.llm.complete_json(
                    build_adjudication_user(
                        draft_speaker=segment.speaker,
                        draft_claim=claim.claim_text,
                        prior_speaker=hit.speaker,
                        prior_claim=hit.claim_text,
                        episode_id=hit.episode_id,
                        episode_title=hit.episode_title or "",
                    ),
                    system=ADJUDICATION_SYSTEM,
                    max_tokens=512,
                    action="contradiction_adjudication",
                )
                verdict, confidence, reason = parse_verdict(payload)
            except Exception as exc:  # noqa: BLE001
                log.warning("adjudication failed for claim %.60s: %s", claim.claim_text, exc)
                continue

            if verdict == VERDICT_CONTRADICTION:
                conflicts.append((hit, confidence, reason))
        return conflicts

    def _adjudicate_collective(
        self, segment: Any, claim: Any, candidates: list[Any]
    ) -> list[tuple[Any, float, str]]:
        """Judge a universal show-history claim against its candidate set in one model call.

        Universal assertions are candidate-set questions: one counterexample is enough. Presenting
        the bounded set together both preserves that logic and avoids ten independent model calls
        whose isolated verdicts proved less reliable in the live synthetic run.
        """

        try:
            payload, _ = self.llm.complete_json(
                build_collective_history_user(
                    draft_speaker=segment.speaker,
                    draft_claim=claim.claim_text,
                    candidates=candidates,
                ),
                system=COLLECTIVE_HISTORY_ADJUDICATION_SYSTEM,
                max_tokens=1024,
                action="collective_history_adjudication",
            )
            if not isinstance(payload, dict) or not isinstance(
                payload.get("contradictions"), list
            ):
                raise LLMError("collective adjudication returned an invalid object")
        except Exception as exc:  # noqa: BLE001
            log.warning("collective adjudication failed for claim %.60s: %s", claim.claim_text, exc)
            return []

        conflicts: list[tuple[Any, float, str]] = []
        seen: set[int] = set()
        for item in payload["contradictions"]:
            if not isinstance(item, dict):
                continue
            candidate = item.get("candidate")
            if isinstance(candidate, bool) or not isinstance(candidate, int):
                continue
            index = candidate - 1
            if index < 0 or index >= len(candidates) or index in seen:
                continue
            try:
                confidence = float(item.get("confidence", 0.0))
            except (TypeError, ValueError):
                confidence = 0.0
            seen.add(index)
            conflicts.append(
                (
                    candidates[index],
                    max(0.0, min(1.0, confidence)),
                    str(item.get("reason", "")).strip(),
                )
            )
        return conflicts

    def finalize(self, ctx: Any) -> list[Finding]:
        return []


def _message(claim: Any, conflicts: list[tuple[Any, float, str]]) -> str:
    episodes = sorted({hit.episode_id for hit, _, _ in conflicts})
    first_hit, _confidence, reason = conflicts[0]

    if len(episodes) == 1:
        where = f"a claim from episode {episodes[0]}" + (
            f' ("{first_hit.episode_title}")' if first_hit.episode_title else ""
        )
    else:
        where = f"claims from episodes {', '.join(str(e) for e in episodes)}"

    message = (
        f'Contradicts {where}. Draft says: "{claim.claim_text}" — '
        f'the show previously said: "{first_hit.claim_text}".'
    )
    if len(conflicts) > 1:
        message += f" ({len(conflicts) - 1} further contradicting claim(s) cited.)"
    if reason:
        message += f" {reason}"
    return message
