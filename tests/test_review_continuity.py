"""C1 continuity check tests (S1-06, FR8-C1, ADR-004)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from conftest import BagOfWordsEmbedder, SemanticRepository
from editorial_brain.chunking import SegmentDraft
from editorial_brain.db import SegmentHit
from editorial_brain.review.continuity import ContinuityCheck


class StubRepo:
    """Returns a fixed hit list, so threshold behaviour can be tested without a corpus."""

    def __init__(self, hits: list[SegmentHit]) -> None:
        self.hits = hits
        self.queries: list[int] = []

    def search_segments(self, embedding, limit=5, exclude_episode_ids=()):
        self.queries.append(limit)
        return self.hits[:limit]


def _hit(similarity: float, episode_id: int = 1004, **kw) -> SegmentHit:
    # SegmentHit stores distance; similarity = 1 - d^2/2 for unit vectors, so invert it here.
    distance = (2 * (1 - similarity)) ** 0.5
    return SegmentHit(
        segment_id=kw.get("segment_id", "s1"),
        episode_id=episode_id,
        speaker=kw.get("speaker", "CAL WHITFIELD"),
        seq=kw.get("seq", 3),
        content=kw.get("content", "The terminal automated stacking and horizontal transport."),
        distance=distance,
        episode_title=kw.get("episode_title", "The Rotterdam Problem"),
    )


LONG_TEXT = (
    "The Port of Rotterdam automated its largest container terminal and throughput rose about "
    "twelve percent in the first full year while headcount fell roughly thirty percent."
)


def _ctx(repo, text=LONG_TEXT, seq=0):
    return SimpleNamespace(
        draft_segments=[SegmentDraft(speaker="CAL WHITFIELD", seq=seq, content=text)],
        repo=repo,
        embedder=BagOfWordsEmbedder(),
    )


def _check(**kw) -> ContinuityCheck:
    return ContinuityCheck(threshold=kw.get("threshold", 0.8), top_k=kw.get("top_k", 5), min_tokens=kw.get("min_tokens", 25))


# --- thresholds -------------------------------------------------------------


def test_hit_above_threshold_is_flagged():
    findings = _check(threshold=0.8).run_unit(_ctx(StubRepo([_hit(0.91)])), 0)
    assert len(findings) == 1
    assert findings[0].check == "C1"
    assert findings[0].severity == "error"


def test_hit_below_threshold_is_ignored():
    assert _check(threshold=0.8).run_unit(_ctx(StubRepo([_hit(0.55)])), 0) == []


def test_threshold_boundary_is_inclusive():
    assert _check(threshold=0.8).run_unit(_ctx(StubRepo([_hit(0.8)])), 0)


def test_no_hits_means_no_findings():
    assert _check().run_unit(_ctx(StubRepo([])), 0) == []


def test_top_k_is_passed_to_the_search():
    repo = StubRepo([_hit(0.9)])
    _check(top_k=3).run_unit(_ctx(repo), 0)
    assert repo.queries == [3]


# --- short-segment gate (ADR-004) -------------------------------------------


def test_short_segments_are_skipped_without_searching():
    """Generic short turns match dozens of prior segments while carrying no editorial content."""
    repo = StubRepo([_hit(0.99)])
    assert _check(min_tokens=25).run_unit(_ctx(repo, text="Right, exactly."), 0) == []
    assert repo.queries == [], "a skipped segment should not cost a vector search"


def test_long_segments_are_searched():
    repo = StubRepo([_hit(0.9)])
    _check(min_tokens=25).run_unit(_ctx(repo), 0)
    assert repo.queries


# --- acknowledged callbacks (ADR-004) ---------------------------------------


@pytest.mark.parametrize(
    "marker",
    [
        "As we discussed last week, the Rotterdam terminal automated its container handling and "
        "throughput rose twelve percent while headcount fell thirty percent.",
        "Back in episode 1004 we covered how the Rotterdam terminal automated container handling "
        "and throughput rose twelve percent while headcount fell thirty percent.",
        "Revisiting the Rotterdam terminal automation, throughput rose twelve percent in the first "
        "year while headcount fell roughly thirty percent over four years.",
        "We've said this before about Rotterdam: the terminal automated container handling and "
        "throughput rose twelve percent while headcount fell thirty percent.",
    ],
)
def test_acknowledged_callback_is_downgraded_not_dropped(marker):
    """The show calls back to itself deliberately. Silently dropping these would make C1
    unfalsifiable; downgrading keeps them visible and unalarming."""
    findings = _check(threshold=0.8).run_unit(_ctx(StubRepo([_hit(0.93)]), text=marker), 0)
    assert len(findings) == 1
    assert findings[0].severity == "info"
    assert "Acknowledged callback" in findings[0].message


def test_unacknowledged_repeat_is_an_error():
    findings = _check(threshold=0.8).run_unit(_ctx(StubRepo([_hit(0.93)])), 0)
    assert findings[0].severity == "error"
    assert "no acknowledgment" in findings[0].message


# --- finding shape ----------------------------------------------------------


def test_one_finding_per_segment_with_every_match_cited():
    hits = [_hit(0.95, 1004), _hit(0.88, 1009, episode_title="The Quiet Layoffs"), _hit(0.4, 1001)]
    findings = _check(threshold=0.8).run_unit(_ctx(StubRepo(hits)), 0)
    assert len(findings) == 1
    assert [c["episode_id"] for c in findings[0].citations] == [1004, 1009]


def test_citations_carry_what_an_editor_needs_to_verify():
    findings = _check(threshold=0.8).run_unit(_ctx(StubRepo([_hit(0.93)])), 0)
    citation = findings[0].citations[0]
    assert citation["episode_id"] == 1004
    assert citation["episode_title"] == "The Rotterdam Problem"
    assert citation["speaker"] == "CAL WHITFIELD"
    assert citation["similarity"] == pytest.approx(0.93, abs=1e-3)
    assert citation["quote"]


def test_finding_records_the_draft_position():
    findings = _check(threshold=0.8).run_unit(_ctx(StubRepo([_hit(0.93)]), seq=17), 0)
    assert findings[0].draft_seq == 17


def test_finalize_produces_nothing():
    assert _check().finalize(_ctx(StubRepo([]))) == []


# --- against a real corpus --------------------------------------------------


def test_ranks_the_true_source_above_unrelated_material(sample_episode_paths):
    """Ranking, not threshold: the threshold needs real embeddings to tune (ADR-002/004).

    What is asserted here is a property of the code — that a draft passage retelling episode 1004
    retrieves 1004 ahead of eight other episodes.
    """
    from editorial_brain.chunking import build_segments
    from editorial_brain.script_parser import parse_script

    embedder = BagOfWordsEmbedder()
    repo = SemanticRepository()
    for path in sample_episode_paths:
        parsed = parse_script(path.read_text(encoding="utf-8"), source_key=path.name)
        segments = build_segments(parsed, 512, 64)
        repo.replace_episode(
            parsed.meta, f"scripts/SAMPLE/{path.name}", segments,
            embedder.embed_documents([s.content for s in segments]),
        )

    hits = repo.search_segments(embedder.embed_query(LONG_TEXT), limit=3)
    assert hits[0].episode_id == 1004, f"expected 1004 first, got {[h.episode_id for h in hits]}"
