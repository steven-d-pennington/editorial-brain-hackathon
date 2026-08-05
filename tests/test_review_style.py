"""C4 style check tests (S1-08, FR8-C4, ADR-005).

These run against the *real* seed file (`infra/seed/style_rules.sql`), not a copy. A regex that does
not match what its rule claims to match fails here rather than in production — which is the point of
keeping the patterns in data.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from conftest import load_seed_style_rules
from editorial_brain.chunking import SegmentDraft, build_segments
from editorial_brain.db import StyleRule
from editorial_brain.review.style import StyleCheck, em_dash_density, repeat_phrase
from editorial_brain.script_parser import parse_script


def _ctx(segments):
    return SimpleNamespace(draft_segments=segments)


def _segment(text: str, seq: int = 0) -> SegmentDraft:
    return SegmentDraft(speaker="MAYA ORTIZ", seq=seq, content=text)


def _run(check: StyleCheck, segments):
    ctx = _ctx(segments)
    findings = []
    for i in range(check.unit_count(ctx)):
        findings.extend(check.run_unit(ctx, i))
    findings.extend(check.finalize(ctx))
    return findings


@pytest.fixture
def check(style_rules) -> StyleCheck:
    return StyleCheck(style_rules)


# --- rule loading -----------------------------------------------------------


def test_all_seed_rules_are_applied(style_rules, check):
    """Every seeded rule must end up in exactly one detection bucket — none silently inert."""
    applied = (
        {r.rule_id for r, _ in check.pattern_rules}
        | {r.rule_id for r in check.segment_detector_rules}
        | {r.rule_id for r in check.draft_detector_rules}
    )
    assert applied == {r.rule_id for r in style_rules}


def test_seed_contains_the_ten_documented_rules(style_rules):
    assert sorted(r.rule_id for r in style_rules) == list(range(1, 11))


def test_every_rule_has_a_detection_mode(style_rules):
    for rule in style_rules:
        assert rule.pattern or rule.detector, f"rule {rule.rule_id} checks nothing"


def test_every_rule_matches_its_own_example_violation(style_rules):
    """The example_violation column is documentation; this keeps it honest."""
    for rule in style_rules:
        if rule.detector or not rule.example_violation:
            continue
        findings = _run(StyleCheck([rule]), [_segment(rule.example_violation)])
        assert findings, f"rule {rule.rule_id} does not match its own example: {rule.example_violation!r}"


def test_invalid_regex_is_reported_not_fatal(caplog):
    rules = [
        StyleRule(rule_id=99, rule_text="broken", severity="warn", pattern="([unclosed"),
        StyleRule(rule_id=1, rule_text="fine", severity="error", pattern=r"\bdelve\b"),
    ]
    check = StyleCheck(rules)
    assert [r.rule_id for r, _ in check.pattern_rules] == [1]
    assert _run(check, [_segment("Let's delve into it.")])


def test_unknown_detector_is_reported_not_fatal():
    check = StyleCheck([StyleRule(rule_id=99, rule_text="x", severity="warn", detector="nope")])
    assert _run(check, [_segment("anything at all here")]) == []


def test_rule_with_neither_pattern_nor_detector_is_skipped():
    check = StyleCheck([StyleRule(rule_id=99, rule_text="x", severity="warn")])
    assert check.pattern_rules == []


# --- detection against the planted draft ------------------------------------


@pytest.fixture
def draft_segments(draft_text):
    parsed = parse_script(draft_text, source_key="1010-draft.md")
    return build_segments(parsed, 512, 64)


@pytest.mark.parametrize(
    "rule_id,label",
    [
        (1, "C4-3 it's not just X it's Y"),
        (2, "C4-2 delve into"),
        (3, "C4-1 in today's rapidly evolving landscape"),
        (4, "C4-5 tricolon padding"),
        (5, "C4-7 'that said' twice"),
        (7, "C4-6 self-answered rhetorical question"),
        (9, "C4-4 hollow intensifier"),
        (10, "C4-8 self-summary"),
    ],
)
def test_planted_style_violation_is_flagged(check, draft_segments, rule_id, label):
    findings = _run(check, draft_segments)
    assert any(f.rule_id == rule_id for f in findings), f"missed {label}"


def test_unplanted_rule_does_not_fire(check, draft_segments):
    """Rule 6 ('the reality is') was deliberately not planted — flagging it would be a false positive."""
    assert not any(f.rule_id == 6 for f in _run(check, draft_segments))


def test_findings_cite_rule_id_and_quote_the_span(check, draft_segments):
    findings = _run(check, draft_segments)
    delve = next(f for f in findings if f.rule_id == 2)
    assert delve.check == "C4"
    assert delve.citations[0]["rule_id"] == 2
    assert "delve into" in delve.citations[0]["span"].lower()
    assert "delve into" in delve.message.lower()


def test_severity_comes_from_the_database(check, draft_segments):
    findings = {f.rule_id: f for f in _run(check, draft_segments)}
    assert findings[3].severity == "error"   # rapidly evolving landscape
    assert findings[9].severity == "info"    # crucial
    assert findings[10].severity == "warn"   # in short


def test_one_finding_per_rule_per_segment(check):
    segment = _segment("Let's delve into it. Then we delve into it again. And delve into it once more.")
    findings = _run(check, [segment])
    assert sum(1 for f in findings if f.rule_id == 2) == 1


def test_findings_carry_draft_position(check, draft_segments):
    for finding in _run(check, draft_segments):
        assert finding.draft_seq is not None or finding.rule_id == 5


# --- aggregate detectors ----------------------------------------------------


def test_em_dash_density_respects_the_limit():
    rule = StyleRule(rule_id=8, rule_text="limit", severity="info", pattern="2", detector="em_dash_density")
    assert em_dash_density(rule, _segment("One — two — fine.")) == []
    assert em_dash_density(rule, _segment("One — two — three — too many.")) != []


def test_em_dash_density_reports_the_count():
    rule = StyleRule(rule_id=8, rule_text="limit", severity="info", pattern="2", detector="em_dash_density")
    finding = em_dash_density(rule, _segment("a — b — c — d"))[0]
    assert "3 em-dashes" in finding.message


def test_em_dash_density_needs_a_numeric_parameter():
    rule = StyleRule(rule_id=8, rule_text="x", severity="info", pattern="lots", detector="em_dash_density")
    assert em_dash_density(rule, _segment("a — b — c — d")) == []


def test_repeat_phrase_ignores_a_single_use():
    rule = StyleRule(rule_id=5, rule_text="x", severity="warn", pattern="that said", detector="repeat_phrase")
    assert repeat_phrase(rule, [_segment("That said, fine.")]) == []


def test_repeat_phrase_flags_a_second_use_across_segments():
    rule = StyleRule(rule_id=5, rule_text="x", severity="warn", pattern="that said", detector="repeat_phrase")
    findings = repeat_phrase(rule, [_segment("That said, one.", 0), _segment("That said, two.", 4)])
    assert len(findings) == 1
    assert "2 times" in findings[0].message
    assert "0, 4" in findings[0].message


def test_repeat_phrase_scans_the_whole_draft_not_an_accumulator():
    """A resumed run starts partway through; whole-draft evaluation is correct regardless."""
    rule = StyleRule(rule_id=5, rule_text="x", severity="warn", pattern="that said", detector="repeat_phrase")
    segments = [_segment("That said, one.", 0), _segment("nothing here", 1), _segment("That said, two.", 2)]
    # Finalize alone — as if every unit had already been processed in a previous invocation.
    assert len(StyleCheck([rule]).finalize(_ctx(segments))) == 1


# --- no model involved ------------------------------------------------------


def test_style_check_is_deterministic(check, draft_segments):
    first = [(f.rule_id, f.draft_seq, f.message) for f in _run(check, draft_segments)]
    second = [(f.rule_id, f.draft_seq, f.message) for f in _run(check, draft_segments)]
    assert first == second


def test_clean_text_produces_no_findings(check):
    clean = _segment(
        "The terminal automated stacking and horizontal transport. Container throughput rose about "
        "twelve percent in the first full year, and headcount fell roughly thirty percent."
    )
    assert _run(check, [clean]) == []
