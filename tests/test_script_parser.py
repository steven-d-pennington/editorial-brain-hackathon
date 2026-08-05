"""Parser tests (S0-10, FR2)."""

from __future__ import annotations

from datetime import date

import pytest
from editorial_brain.script_parser import (
    ScriptParseError,
    parse_front_matter,
    parse_script,
)

BASIC = """---
episode_id: 42
show: SAMPLE
title: A Test Episode
air_date: 2026-03-01
runtime_min: 38.5
---

## Cold open

**MAYA ORTIZ:** First line of the show.

**PRIYA RAMAN:** A reply that wraps
across two source lines.
"""


def test_parses_front_matter_and_turns():
    parsed = parse_script(BASIC)
    assert parsed.meta.episode_id == 42
    assert parsed.meta.show == "SAMPLE"
    assert parsed.meta.title == "A Test Episode"
    assert parsed.meta.air_date == date(2026, 3, 1)
    assert parsed.meta.runtime_min == 38.5
    assert len(parsed.turns) == 2
    assert parsed.turns[0].speaker == "MAYA ORTIZ"


def test_wrapped_lines_join_into_one_turn():
    parsed = parse_script(BASIC)
    assert parsed.turns[1].text == "A reply that wraps across two source lines."


def test_headings_and_rules_are_dropped():
    parsed = parse_script(BASIC)
    assert all("Cold open" not in t.text for t in parsed.turns)


def test_bare_allcaps_speaker_form():
    parsed = parse_script(
        """---
episode_id: 1
show: S
title: T
---

CAL WHITFIELD: Bare form works too.
"""
    )
    assert parsed.turns[0].speaker == "CAL WHITFIELD"
    assert parsed.turns[0].text == "Bare form works too."


def test_prose_colon_is_not_mistaken_for_a_speaker():
    """The bare-speaker pattern must not swallow ordinary sentences containing a colon."""
    parsed = parse_script(
        """---
episode_id: 1
show: S
title: T
---

**MAYA ORTIZ:** Here is the thing: nobody audited it. That is one turn,
not two.
"""
    )
    assert len(parsed.turns) == 1
    assert "nobody audited it" in parsed.turns[0].text


def test_stage_directions_are_dropped():
    parsed = parse_script(
        """---
episode_id: 1
show: S
title: T
---

**MAYA ORTIZ:** Before.

[laughter]

**THEO LINDQVIST:** After.
"""
    )
    assert len(parsed.turns) == 2
    assert "laughter" not in " ".join(t.text for t in parsed.turns)


def test_paragraph_breaks_survive_within_a_turn():
    parsed = parse_script(
        """---
episode_id: 1
show: S
title: T
---

**MAYA ORTIZ:** First paragraph.

    Continued here after a blank line, still Maya.
"""
    )
    assert len(parsed.turns) == 1
    assert "\n\n" in parsed.turns[0].text


def test_preamble_before_first_speaker_is_ignored():
    parsed = parse_script(
        """---
episode_id: 1
show: S
title: T
---

<!-- an editorial note that is not speech -->

**MAYA ORTIZ:** The first real line.
"""
    )
    assert len(parsed.turns) == 1
    assert "editorial note" not in parsed.turns[0].text


@pytest.mark.parametrize(
    "body,expected",
    [
        ("---\nshow: S\ntitle: T\n---\n\n**A:** x", "episode_id"),
        ("---\nepisode_id: 1\ntitle: T\n---\n\n**A:** x", "show"),
        ("---\nepisode_id: 1\nshow: S\n---\n\n**A:** x", "title"),
    ],
)
def test_missing_required_front_matter_is_an_error(body, expected):
    with pytest.raises(ScriptParseError, match=expected):
        parse_script(body)


def test_non_integer_episode_id_is_an_error():
    with pytest.raises(ScriptParseError, match="episode_id"):
        parse_script("---\nepisode_id: abc\nshow: S\ntitle: T\n---\n\n**A:** x")


def test_bad_air_date_is_an_error():
    with pytest.raises(ScriptParseError, match="air_date"):
        parse_script("---\nepisode_id: 1\nshow: S\ntitle: T\nair_date: March 1\n---\n\n**A:** x")


def test_unterminated_front_matter_is_an_error():
    with pytest.raises(ScriptParseError, match="never closed"):
        parse_script("---\nepisode_id: 1\nshow: S\ntitle: T\n\n**A:** x")


def test_script_with_no_turns_is_an_error():
    with pytest.raises(ScriptParseError, match="no speaker turns"):
        parse_script("---\nepisode_id: 1\nshow: S\ntitle: T\n---\n\nJust prose, no speakers.\n")


def test_front_matter_absent_returns_original_body():
    meta, body = parse_front_matter("**A:** no front matter here")
    assert meta == {}
    assert body.startswith("**A:**")


def test_quoted_front_matter_values_are_unquoted():
    parsed = parse_script('---\nepisode_id: 1\nshow: S\ntitle: "Quoted Title"\n---\n\n**A:** x')
    assert parsed.meta.title == "Quoted Title"
