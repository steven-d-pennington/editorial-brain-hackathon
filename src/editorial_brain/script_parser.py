"""Parse episode scripts into ordered speaker turns (FR2).

Script format (see sample-corpus/README.md for the full spec):

    ---
    episode_id: 1004
    show: SAMPLE
    title: The Rotterdam Problem
    air_date: 2026-02-11
    runtime_min: 38
    ---

    ## Cold open

    **MAYA ORTIZ:** Welcome back to Parallax.

    **PRIYA RAMAN:** I want to push on that, because the audit trail
    is the whole argument.

Rules:
  - YAML-ish front matter, one `key: value` per line. Parsed by hand rather than with PyYAML so the
    Lambda package stays dependency-light.
  - A speaker turn starts at `**NAME:**` or a bare all-caps `NAME:`. Following lines belong to that
    turn until the next speaker line.
  - Markdown headings and horizontal rules are structural; they are dropped.
  - A line that is entirely a bracketed stage direction (`[laughter]`) is dropped — it is not
    speech, and embedding it pollutes the vector space with noise that matches every other
    episode's stage directions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

FRONT_MATTER_DELIM = "---"

# **MAYA ORTIZ:** text   /   **Maya Ortiz:** text
_BOLD_SPEAKER = re.compile(r"^\*\*\s*([^*:]{1,60}?)\s*:\s*\*\*\s*(.*)$")
# MAYA ORTIZ: text  — bare form, all-caps only, so ordinary prose containing a colon is not
# mistaken for a speaker turn ("The reality is: nobody audited it").
_BARE_SPEAKER = re.compile(r"^([A-Z][A-Z0-9 .'\-]{1,59}):\s+(.*)$")

_STAGE_DIRECTION = re.compile(r"^\[[^\]]*\]$")
_HEADING = re.compile(r"^#{1,6}\s")
_HRULE = re.compile(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$")

_REQUIRED_META = ("episode_id", "show", "title")


class ScriptParseError(Exception):
    """Raised when a script cannot be parsed into speaker turns."""


@dataclass(frozen=True)
class Turn:
    """One uninterrupted stretch of speech by one speaker."""

    speaker: str
    text: str


@dataclass(frozen=True)
class EpisodeMeta:
    episode_id: int
    show: str
    title: str
    air_date: date | None = None
    runtime_min: float | None = None


@dataclass(frozen=True)
class ParsedScript:
    meta: EpisodeMeta
    turns: list[Turn] = field(default_factory=list)


def parse_front_matter(text: str) -> tuple[dict[str, str], str]:
    """Split leading `---` front matter from the body.

    Returns (metadata dict, remaining body). No front matter yields ({}, original text).
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != FRONT_MATTER_DELIM:
        return {}, text

    meta: dict[str, str] = {}
    for idx, line in enumerate(lines[1:], start=1):
        if line.strip() == FRONT_MATTER_DELIM:
            return meta, "\n".join(lines[idx + 1 :])
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, sep, value = stripped.partition(":")
        if not sep:
            raise ScriptParseError(f"malformed front matter line: {line!r}")
        meta[key.strip()] = value.strip().strip("\"'")

    raise ScriptParseError("front matter opened with '---' but was never closed")


def _coerce_meta(raw: dict[str, str], source_key: str) -> EpisodeMeta:
    missing = [k for k in _REQUIRED_META if not raw.get(k)]
    if missing:
        raise ScriptParseError(
            f"{source_key}: front matter missing required key(s): {', '.join(missing)}"
        )

    try:
        episode_id = int(raw["episode_id"])
    except ValueError as exc:
        raise ScriptParseError(
            f"{source_key}: episode_id must be an integer, got {raw['episode_id']!r}"
        ) from exc

    air_date: date | None = None
    if raw.get("air_date"):
        try:
            air_date = date.fromisoformat(raw["air_date"])
        except ValueError as exc:
            raise ScriptParseError(
                f"{source_key}: air_date must be ISO format YYYY-MM-DD, got {raw['air_date']!r}"
            ) from exc

    runtime_min: float | None = None
    if raw.get("runtime_min"):
        try:
            runtime_min = float(raw["runtime_min"])
        except ValueError as exc:
            raise ScriptParseError(
                f"{source_key}: runtime_min must be a number, got {raw['runtime_min']!r}"
            ) from exc

    return EpisodeMeta(
        episode_id=episode_id,
        show=raw["show"],
        title=raw["title"],
        air_date=air_date,
        runtime_min=runtime_min,
    )


def _match_speaker(line: str) -> tuple[str, str] | None:
    for pattern in (_BOLD_SPEAKER, _BARE_SPEAKER):
        m = pattern.match(line)
        if m:
            return m.group(1).strip(), m.group(2).strip()
    return None


def _normalize(lines: list[str]) -> str:
    """Join a turn's raw lines: wrap within a paragraph, blank line between paragraphs."""
    paragraphs: list[str] = []
    current: list[str] = []
    for line in lines:
        if line.strip():
            current.append(line.strip())
        elif current:
            paragraphs.append(" ".join(current))
            current = []
    if current:
        paragraphs.append(" ".join(current))
    return "\n\n".join(paragraphs).strip()


def parse_script(text: str, source_key: str = "<script>") -> ParsedScript:
    """Parse a full script into metadata plus ordered speaker turns."""
    raw_meta, body = parse_front_matter(text)
    meta = _coerce_meta(raw_meta, source_key)

    turns: list[Turn] = []
    speaker: str | None = None
    buffer: list[str] = []

    def flush() -> None:
        if speaker is None:
            return
        content = _normalize(buffer)
        if content:
            turns.append(Turn(speaker=speaker, text=content))

    for raw_line in body.splitlines():
        line = raw_line.rstrip()

        if _HEADING.match(line) or _HRULE.match(line) or _STAGE_DIRECTION.match(line.strip()):
            continue

        hit = _match_speaker(line)
        if hit:
            flush()
            speaker, first = hit
            buffer = [first] if first else []
            continue

        if speaker is not None:
            buffer.append(line)
        # Text before the first speaker line is preamble; ignore it.

    flush()

    if not turns:
        raise ScriptParseError(
            f"{source_key}: no speaker turns found. Expected lines like '**MAYA ORTIZ:** ...'"
        )

    return ParsedScript(meta=meta, turns=turns)
