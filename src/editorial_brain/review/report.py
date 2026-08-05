"""Review report rendering (S1-09, FR7): findings out as JSON and as markdown.

The JSON is what the Sprint 2 UI and the report API consume. The markdown is what the owner actually
reads on a Tuesday before recording, so it is ordered the way an editor works — severity first, then
draft order — and every finding carries the citation that justifies it. A finding the editor cannot
verify against a source is one they will learn to ignore.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from .findings import Finding, SEVERITIES, sort_findings
from .runner import ReviewResult

_SEVERITY_LABEL = {"error": "ERROR", "warn": "WARN", "info": "INFO"}

_CHECK_NAMES = {
    "C1": "Continuity",
    "C2": "Contradiction",
    "C3": "Character consistency",
    "C4": "Style",
}


def summarize_findings(findings: Sequence[Finding | Mapping[str, Any]]) -> dict[str, Any]:
    """Return the report/API count projection for finding objects or persisted JSON.

    The browser read model consumes the same JSONB finding shape that the report renderer writes.
    Keeping the aggregation here stops the report and future read-only API from quietly disagreeing
    about counts as the finding contract grows (FR7, FR9a).
    """
    by_severity = {s: 0 for s in SEVERITIES}
    by_check: dict[str, int] = {}
    for finding in findings:
        if isinstance(finding, Finding):
            severity = finding.severity
            check = finding.check
        else:
            severity = str(finding.get("severity", ""))
            check = str(finding.get("check", ""))
        if severity in by_severity:
            by_severity[severity] += 1
        if check:
            by_check[check] = by_check.get(check, 0) + 1
    return {"total": len(findings), "by_severity": by_severity, "by_check": by_check}


def build_report(result: ReviewResult, *, draft_title: str | None = None, script_key: str | None = None) -> dict[str, Any]:
    findings = sort_findings(list(result.findings))

    return {
        "run_id": result.run_id,
        "episode_ref": result.episode_ref,
        "draft_title": draft_title,
        "script_key": script_key,
        "status": result.status,
        "resumed": result.resumed,
        "units_processed": result.units_processed,
        "checks_state": result.checks_state,
        "summary": summarize_findings(findings),
        "findings": [f.as_dict() for f in findings],
    }


def render_json(result: ReviewResult, **kwargs: Any) -> str:
    return json.dumps(build_report(result, **kwargs), indent=2)


def render_markdown(result: ReviewResult, *, draft_title: str | None = None, script_key: str | None = None) -> str:
    report = build_report(result, draft_title=draft_title, script_key=script_key)
    findings = [Finding.from_dict(f) for f in report["findings"]]
    summary = report["summary"]

    lines: list[str] = []
    lines.append(f"# Review report — {draft_title or result.episode_ref}")
    lines.append("")
    lines.append(f"- **Run:** `{result.run_id}`")
    lines.append(f"- **Status:** {result.status}" + (" (resumed)" if result.resumed else ""))
    lines.append(
        "- **Findings:** "
        + (
            ", ".join(
                f"{summary['by_severity'][s]} {s}" for s in SEVERITIES if summary["by_severity"].get(s)
            )
            or "none"
        )
    )
    if summary["by_check"]:
        lines.append(
            "- **By check:** "
            + ", ".join(
                f"{_CHECK_NAMES.get(k, k)} ({k}): {v}" for k, v in sorted(summary["by_check"].items())
            )
        )
    lines.append("")

    if not findings:
        lines.append("No findings. The draft is consistent with the archive and the style rules.")
        lines.append("")
        return "\n".join(lines)

    for severity in SEVERITIES:
        group = [f for f in findings if f.severity == severity]
        if not group:
            continue

        lines.append(f"## {_SEVERITY_LABEL[severity]} ({len(group)})")
        lines.append("")
        for finding in group:
            heading = f"{_CHECK_NAMES.get(finding.check, finding.check)} [{finding.check}]"
            if finding.rule_id is not None:
                heading += f" · rule {finding.rule_id}"
            if finding.draft_seq is not None:
                heading += f" · draft segment {finding.draft_seq}"
            lines.append(f"### {heading}")
            lines.append("")
            lines.append(finding.message)
            lines.append("")
            if finding.draft_excerpt:
                lines.append(f"> {finding.draft_excerpt}")
                lines.append("")
            for citation in finding.citations:
                lines.append(_render_citation(citation))
            lines.append("")

    return "\n".join(lines)


def _render_citation(citation: dict[str, Any]) -> str:
    # Style citations point at a rule; continuity and contradiction citations point at the archive.
    if "episode_id" not in citation:
        rule_id = citation.get("rule_id")
        span = citation.get("span", "")
        return f'- Rule {rule_id} — offending text: `{span}`'

    episode = citation["episode_id"]
    title = citation.get("episode_title")
    label = f'episode {episode}' + (f' "{title}"' if title else "")
    similarity = citation.get("similarity")
    bits = [f"- **{label}**"]
    if similarity is not None:
        bits.append(f"(similarity {similarity:.2f})")
    if citation.get("speaker"):
        bits.append(f"— {citation['speaker']}")

    line = " ".join(bits)
    quote = citation.get("prior_claim") or citation.get("quote")
    if quote:
        line += f'\n  > {quote}'
    return line
