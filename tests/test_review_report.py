"""Report rendering tests (S1-09, FR7)."""

from __future__ import annotations

import json

from editorial_brain.review.findings import (
    Finding,
    consolidate_findings,
    excerpt,
    severity_rank,
    sort_findings,
)
from editorial_brain.review.report import build_report, render_json, render_markdown, summarize_findings
from editorial_brain.review.runner import ReviewResult

C1 = Finding(
    check="C1", severity="error", draft_excerpt="The Port of Rotterdam automated its terminal.",
    message="This ground was already covered in episode 1004.", draft_seq=2,
    citations=[{"episode_id": 1004, "episode_title": "The Rotterdam Problem", "speaker": "CAL WHITFIELD",
                "similarity": 0.87, "quote": "Container throughput rose about twelve percent."}],
)
C4 = Finding(
    check="C4", severity="warn", draft_excerpt="So, in short, the bargain is struck.",
    message='Panelists do not summarize their own point. Offending text: "in short"', rule_id=10, draft_seq=11,
    citations=[{"rule_id": 10, "span": "in short", "severity": "warn"}],
)
INFO = Finding(check="C4", severity="info", draft_excerpt="It's a crucial example.",
               message="No hollow intensifiers.", rule_id=9, draft_seq=4)


def _result(findings=(), status="complete", **kw) -> ReviewResult:
    return ReviewResult(
        run_id=kw.get("run_id", "run-1"), episode_ref=kw.get("episode_ref", "1010-draft"),
        status=status, findings=list(findings), checks_state=kw.get("checks_state", {}),
        resumed=kw.get("resumed", False), units_processed=kw.get("units_processed", 12),
    )


# --- ordering ---------------------------------------------------------------


def test_findings_sort_by_severity_then_draft_order():
    ordered = sort_findings([INFO, C4, C1])
    assert [f.severity for f in ordered] == ["error", "warn", "info"]


def test_same_severity_sorts_by_draft_position():
    a = Finding(check="C4", severity="warn", draft_excerpt="", message="later", draft_seq=9)
    b = Finding(check="C4", severity="warn", draft_excerpt="", message="earlier", draft_seq=1)
    assert [f.message for f in sort_findings([a, b])] == ["earlier", "later"]


def test_findings_without_a_position_sort_last():
    a = Finding(check="C4", severity="warn", draft_excerpt="", message="aggregate")
    b = Finding(check="C4", severity="warn", draft_excerpt="", message="positioned", draft_seq=3)
    assert [f.message for f in sort_findings([a, b])] == ["positioned", "aggregate"]


def test_unknown_severity_sorts_last():
    assert severity_rank("catastrophic") > severity_rank("info")


def test_consolidates_adjacent_c1_passages_and_preserves_citations():
    adjacent = Finding(
        check="C1",
        severity="error",
        draft_excerpt="The transition fund was negotiated first.",
        message="Also covered in episode 1004.",
        draft_seq=3,
        citations=[{"episode_id": 1004, "segment_id": "second", "quote": "fund"}],
    )
    merged = consolidate_findings([C1, adjacent])
    assert len(merged) == 1
    assert {citation.get("segment_id") for citation in merged[0].citations} == {"second", None}
    assert "Consolidated 2 related draft passages" in merged[0].message


def test_consolidates_related_c2_claims_in_one_turn_but_not_unrelated_claims():
    def c2(claim: str, episode: int) -> Finding:
        return Finding(
            check="C2",
            severity="error",
            draft_excerpt="Audit paragraph.",
            message=claim,
            draft_seq=8,
            citations=[{"episode_id": episode, "claim_id": str(episode), "draft_claim": claim}],
        )

    voluntary = c2("Model audits should stay voluntary rather than mandatory.", 1002)
    capture = c2("A mandatory audit regime creates a captured auditing industry.", 1007)
    deadline = c2("The filing deadline is 2027.", 1006)
    merged = consolidate_findings([voluntary, capture, deadline])
    assert len(merged) == 2
    audit = next(finding for finding in merged if len(finding.citations) == 2)
    assert {citation["episode_id"] for citation in audit.citations} == {1002, 1007}


# --- structure --------------------------------------------------------------


def test_report_summary_counts():
    report = build_report(_result([C1, C4, INFO]))
    assert report["summary"]["total"] == 3
    assert report["summary"]["by_severity"] == {"error": 1, "warn": 1, "info": 1}
    assert report["summary"]["by_check"] == {"C1": 1, "C4": 2}


def test_summary_accepts_persisted_finding_dicts_for_the_read_api():
    summary = summarize_findings([C1.as_dict(), C4.as_dict()])
    assert summary == {
        "total": 2,
        "by_severity": {"error": 1, "warn": 1, "info": 0},
        "by_check": {"C1": 1, "C4": 1},
    }


def test_report_carries_run_metadata():
    report = build_report(_result([C1], resumed=True), draft_title="1010-draft", script_key="drafts/x.md")
    assert report["run_id"] == "run-1"
    assert report["resumed"] is True
    assert report["script_key"] == "drafts/x.md"
    assert report["units_processed"] == 12


def test_json_is_valid_and_round_trips():
    payload = json.loads(render_json(_result([C1, C4])))
    assert len(payload["findings"]) == 2
    assert Finding.from_dict(payload["findings"][0]).check == "C1"


def test_finding_round_trips_through_a_dict():
    assert Finding.from_dict(C1.as_dict()) == C1


def test_finding_dict_matches_the_prd_shape():
    keys = set(C1.as_dict())
    assert {"check", "severity", "draft_excerpt", "message", "citations", "rule_id"} <= keys


# --- markdown ---------------------------------------------------------------


def test_markdown_groups_by_severity():
    md = render_markdown(_result([C1, C4, INFO]))
    assert "## ERROR (1)" in md
    assert "## WARN (1)" in md
    assert "## INFO (1)" in md
    assert md.index("## ERROR") < md.index("## WARN") < md.index("## INFO")


def test_markdown_names_the_check():
    assert "Continuity [C1]" in render_markdown(_result([C1]))


def test_markdown_shows_the_rule_id_for_style_findings():
    assert "rule 10" in render_markdown(_result([C4]))


def test_markdown_quotes_the_draft():
    assert "> The Port of Rotterdam automated its terminal." in render_markdown(_result([C1]))


def test_markdown_renders_archive_citations_with_similarity():
    md = render_markdown(_result([C1]))
    assert 'episode 1004 "The Rotterdam Problem"' in md
    assert "similarity 0.87" in md
    assert "Container throughput rose" in md


def test_markdown_renders_style_citations_as_rules():
    md = render_markdown(_result([C4]))
    assert "Rule 10" in md
    assert "`in short`" in md


def test_empty_report_says_so_plainly():
    md = render_markdown(_result([]))
    assert "No findings" in md
    assert "## ERROR" not in md


def test_markdown_marks_a_resumed_run():
    assert "(resumed)" in render_markdown(_result([C1], resumed=True))


def test_markdown_reports_a_parked_run_status():
    assert "pending" in render_markdown(_result([C1], status="pending"))


def test_markdown_header_uses_the_draft_title():
    assert "# Review report — The Automation Bargain" in render_markdown(
        _result([C1]), draft_title="The Automation Bargain"
    )


# --- excerpting -------------------------------------------------------------


def test_excerpt_collapses_whitespace():
    assert excerpt("a\n\n  b\tc") == "a b c"


def test_excerpt_truncates_on_a_word_boundary():
    out = excerpt("word " * 200, limit=50)
    assert len(out) <= 51
    assert out.endswith("…")
    assert not out.rstrip("…").endswith("wor")


def test_short_text_is_not_truncated():
    assert excerpt("short enough") == "short enough"
