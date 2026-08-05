"""Chunk long speaker turns into embeddable segments (FR2).

Why chunk at all: a five-minute monologue embedded as one vector averages away everything specific
in it, and specificity is exactly what continuity search (C1) needs. Chunking keeps each vector
about one thing.

Token counts are estimated, not exact. Bedrock's embedding models do not expose a local tokenizer,
and pulling in `tiktoken` (a different tokenizer, wrong answers, 5 MB) to get precise counts for a
threshold that is itself a tuning knob would be false precision. The chars/4 heuristic is standard
for English prose and errs slightly high, which is the safe direction — it under-fills chunks rather
than overflowing the model's input limit.
"""

from __future__ import annotations

import math
import re

from .script_parser import ParsedScript

# Sentence boundary: terminal punctuation followed by whitespace. Deliberately simple — the failure
# mode (splitting "Dr. Chen" into two units) costs a slightly small chunk, not a correctness bug.
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")

_CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    """Approximate token count for English prose. Never returns 0 for non-empty text."""
    if not text:
        return 0
    return max(1, math.ceil(len(text) / _CHARS_PER_TOKEN))


def _split_words(unit: str, max_tokens: int) -> list[str]:
    """Hard-split an over-long unit on word boundaries."""
    words = unit.split()
    pieces: list[str] = []
    current: list[str] = []
    for word in words:
        candidate = current + [word]
        if current and estimate_tokens(" ".join(candidate)) > max_tokens:
            pieces.append(" ".join(current))
            current = [word]
        else:
            current = candidate
    if current:
        pieces.append(" ".join(current))
    return pieces or [unit]


def _split_units(text: str, max_tokens: int) -> list[str]:
    """Split text into sentence-ish units, each no larger than max_tokens."""
    units: list[str] = []
    for paragraph in text.split("\n\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        for sentence in _SENTENCE_SPLIT.split(paragraph):
            sentence = sentence.strip()
            if not sentence:
                continue
            if estimate_tokens(sentence) > max_tokens:
                units.extend(_split_words(sentence, max_tokens))
            else:
                units.append(sentence)
    return units


def _overlap_tail(units: list[str], overlap_tokens: int) -> list[str]:
    """Trailing units of a chunk whose combined size fits in the overlap budget."""
    if overlap_tokens <= 0:
        return []
    tail: list[str] = []
    total = 0
    for unit in reversed(units):
        cost = estimate_tokens(unit)
        if total + cost > overlap_tokens:
            break
        tail.insert(0, unit)
        total += cost
    return tail


def chunk_text(text: str, max_tokens: int, overlap_tokens: int) -> list[str]:
    """Split text into overlapping chunks of at most ~max_tokens each.

    Overlap exists so a sentence straddling a chunk boundary still appears whole in one of them;
    without it, the most quotable line in a turn can end up split across two vectors and match
    nothing.
    """
    if not text.strip():
        return []

    units = _split_units(text, max_tokens)
    if not units:
        return []

    chunks: list[str] = []
    current: list[str] = []
    current_tokens = 0

    for unit in units:
        cost = estimate_tokens(unit)
        if current and current_tokens + cost > max_tokens:
            chunks.append(" ".join(current))

            carry = _overlap_tail(current, overlap_tokens)
            # The carry must be a strict suffix, or the next chunk repeats this one forever.
            if len(carry) >= len(current):
                carry = carry[1:]
            # And it must leave room for the unit that triggered the split.
            if sum(estimate_tokens(u) for u in carry) + cost > max_tokens:
                carry = []

            current = list(carry)
            current_tokens = sum(estimate_tokens(u) for u in current)

        current.append(unit)
        current_tokens += cost

    if current:
        chunks.append(" ".join(current))

    return chunks


class SegmentDraft:
    """A segment ready to be embedded and written: speaker, position, text."""

    __slots__ = ("speaker", "seq", "content")

    def __init__(self, speaker: str, seq: int, content: str) -> None:
        self.speaker = speaker
        self.seq = seq
        self.content = content

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"SegmentDraft(seq={self.seq}, speaker={self.speaker!r}, content={self.content[:40]!r})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SegmentDraft):
            return NotImplemented
        return (self.speaker, self.seq, self.content) == (other.speaker, other.seq, other.content)


def build_segments(parsed: ParsedScript, max_tokens: int, overlap_tokens: int) -> list[SegmentDraft]:
    """Flatten parsed turns into ordered, chunked segments.

    `seq` is a single monotonic counter across the whole episode, not per-turn — it is the episode's
    reading order, and `UNIQUE (episode_id, seq)` in the schema depends on it being unique.
    """
    segments: list[SegmentDraft] = []
    seq = 0
    for turn in parsed.turns:
        for chunk in chunk_text(turn.text, max_tokens, overlap_tokens):
            segments.append(SegmentDraft(speaker=turn.speaker, seq=seq, content=chunk))
            seq += 1
    return segments
