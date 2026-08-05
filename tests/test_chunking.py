"""Chunking tests (S0-10, FR2)."""

from __future__ import annotations

import pytest
from editorial_brain.chunking import build_segments, chunk_text, estimate_tokens
from editorial_brain.script_parser import ParsedScript, Turn, EpisodeMeta

META = EpisodeMeta(episode_id=1, show="S", title="T")


def test_short_text_is_one_chunk():
    assert chunk_text("A short line.", max_tokens=100, overlap_tokens=10) == ["A short line."]


def test_empty_text_yields_no_chunks():
    assert chunk_text("   \n  ", max_tokens=100, overlap_tokens=10) == []


def test_long_text_splits():
    text = " ".join(f"Sentence number {i} about container terminals." for i in range(60))
    chunks = chunk_text(text, max_tokens=50, overlap_tokens=10)
    assert len(chunks) > 1


def test_chunks_respect_the_token_ceiling():
    text = " ".join(f"Sentence number {i} about the audit regime." for i in range(80))
    chunks = chunk_text(text, max_tokens=60, overlap_tokens=12)
    # The ceiling is on estimated tokens; allow the last unit to push slightly past it, since units
    # are never split mid-sentence unless they alone exceed the max.
    assert all(estimate_tokens(c) <= 60 + 20 for c in chunks)


def test_overlap_repeats_content_between_neighbours():
    text = " ".join(f"Distinct sentence {i} here." for i in range(40))
    chunks = chunk_text(text, max_tokens=40, overlap_tokens=15)
    assert len(chunks) >= 2
    # Some token from the tail of chunk 0 should reappear at the head of chunk 1.
    tail_words = set(chunks[0].split()[-6:])
    head_words = set(chunks[1].split()[:6])
    assert tail_words & head_words


def test_no_overlap_when_overlap_is_zero():
    text = " ".join(f"Sentence {i} stands alone." for i in range(40))
    chunks = chunk_text(text, max_tokens=40, overlap_tokens=0)
    assert len(chunks) >= 2
    assert chunks[0].split()[-3:] != chunks[1].split()[:3]


def test_single_sentence_longer_than_max_is_hard_split():
    text = "word " * 800
    chunks = chunk_text(text.strip(), max_tokens=50, overlap_tokens=10)
    assert len(chunks) > 1
    assert all(estimate_tokens(c) <= 70 for c in chunks)


def test_chunking_always_terminates_with_aggressive_overlap():
    """Overlap close to max_tokens must not produce an infinite carry loop.

    This is the failure mode the strict-suffix guard in chunk_text exists to prevent: if the carried
    overlap can equal the chunk it came from, the next chunk never advances.
    """
    text = " ".join(f"Sentence {i} about provenance." for i in range(50))
    chunks = chunk_text(text, max_tokens=30, overlap_tokens=29)
    assert 1 < len(chunks) < 500


@pytest.mark.parametrize("max_tokens,overlap", [(20, 5), (50, 10), (200, 40), (512, 64)])
def test_all_content_is_preserved_across_parameter_choices(max_tokens, overlap):
    """No sentence may be silently dropped, whatever the chunk settings."""
    sentences = [f"Unique marker {i} in the corpus." for i in range(30)]
    text = " ".join(sentences)
    joined = " ".join(chunk_text(text, max_tokens=max_tokens, overlap_tokens=overlap))
    for i in range(30):
        assert f"Unique marker {i}" in joined


def test_build_segments_numbers_sequentially_across_turns():
    parsed = ParsedScript(
        meta=META,
        turns=[Turn("MAYA", "Short one."), Turn("PRIYA", "Short two."), Turn("CAL", "Short three.")],
    )
    segments = build_segments(parsed, max_tokens=100, overlap_tokens=10)
    assert [s.seq for s in segments] == [0, 1, 2]
    assert [s.speaker for s in segments] == ["MAYA", "PRIYA", "CAL"]


def test_build_segments_keeps_speaker_across_chunks_of_one_turn():
    long_turn = " ".join(f"Sentence {i} from a monologue." for i in range(60))
    parsed = ParsedScript(meta=META, turns=[Turn("CAL WHITFIELD", long_turn)])
    segments = build_segments(parsed, max_tokens=40, overlap_tokens=8)
    assert len(segments) > 1
    assert all(s.speaker == "CAL WHITFIELD" for s in segments)
    assert [s.seq for s in segments] == list(range(len(segments)))


def test_seq_is_unique_which_the_schema_depends_on():
    parsed = ParsedScript(
        meta=META,
        turns=[Turn("A", " ".join(f"Line {i}." for i in range(40))) for _ in range(3)],
    )
    segments = build_segments(parsed, max_tokens=30, overlap_tokens=5)
    seqs = [s.seq for s in segments]
    assert len(seqs) == len(set(seqs))


def test_estimate_tokens_is_never_zero_for_nonempty_text():
    assert estimate_tokens("a") >= 1
    assert estimate_tokens("") == 0
