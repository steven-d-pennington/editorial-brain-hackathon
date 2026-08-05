"""C1 — Continuity (FR8-C1).

For each draft segment, search episodic memory for prior segments covering the same ground. This is
the check that needs the archive: spotting that a draft re-tells a story from six weeks ago requires
remembering six weeks ago, which is the whole premise of the product.

Thresholds and the callback-downgrade rule come from ADR-004.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from ..chunking import estimate_tokens
from .findings import Finding, excerpt

log = logging.getLogger(__name__)

# Phrases by which a draft acknowledges it is revisiting prior material. The show calls back to
# itself deliberately, so an acknowledged repeat is editorially fine — it is the *unacknowledged*
# one that is a mistake. Matching these downgrades the finding rather than dropping it (ADR-004).
_CALLBACK_MARKERS = re.compile(
    r"\b(?:"
    r"as (?:we|i) (?:discussed|said|mentioned|covered|noted)"
    r"|we(?:'ve| have) (?:said|discussed|covered|talked about)"
    r"|last (?:week|episode|time)"
    r"|back in episode"
    r"|(?:in|since) episode \w+"
    r"|returning to"
    r"|revisit(?:ing)?"
    r"|to recap"
    r"|earlier (?:this|in the) (?:season|series|show)"
    r")\b",
    re.IGNORECASE,
)


class ContinuityCheck:
    """Flags draft segments that repeat previously aired material."""

    key = "C1"

    def __init__(self, threshold: float, top_k: int, min_tokens: int) -> None:
        self.threshold = threshold
        self.top_k = top_k
        self.min_tokens = min_tokens

    def unit_count(self, ctx: Any) -> int:
        return len(ctx.draft_segments)

    def run_unit(self, ctx: Any, index: int) -> list[Finding]:
        segment = ctx.draft_segments[index]

        # Short turns are generic ("That's the thing I keep coming back to") and match dozens of
        # prior segments while carrying no editorial content. Gating on length removes that class of
        # false positive more cheaply than raising the threshold, which would also hide real repeats.
        if estimate_tokens(segment.content) < self.min_tokens:
            return []

        vector = ctx.embedder.embed_query(segment.content)
        hits = ctx.repo.search_segments(vector, limit=self.top_k)

        matches = [h for h in hits if h.similarity >= self.threshold]
        if not matches:
            return []

        acknowledged = bool(_CALLBACK_MARKERS.search(segment.content))
        best = matches[0]

        if acknowledged:
            severity = "info"
            message = (
                f"Acknowledged callback to episode {best.episode_id} "
                f"({best.similarity:.2f} similarity). Flagged for awareness, not as an error."
            )
        else:
            severity = "error"
            titles = ", ".join(
                sorted({f'{m.episode_id} "{m.episode_title}"' for m in matches if m.episode_title})
            )
            message = (
                f"This ground was already covered in episode {best.episode_id} "
                f"({best.similarity:.2f} similarity) with no acknowledgment in the draft."
                + (f" Related prior coverage: {titles}." if titles else "")
            )

        return [
            Finding(
                check=self.key,
                severity=severity,
                draft_excerpt=excerpt(segment.content),
                message=message,
                draft_seq=segment.seq,
                citations=[
                    {
                        "episode_id": m.episode_id,
                        "episode_title": m.episode_title,
                        "segment_id": m.segment_id,
                        "speaker": m.speaker,
                        "seq": m.seq,
                        "similarity": round(m.similarity, 4),
                        "quote": excerpt(m.content, 200),
                    }
                    for m in matches
                ],
            )
        ]

    def finalize(self, ctx: Any) -> list[Finding]:
        return []
