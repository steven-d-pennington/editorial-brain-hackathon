"""C4 — Style (FR8-C4), per ADR-005.

Rules come from the `style_rules` table. Detection is regex for pattern-shaped rules and a named
code detector for aggregate rules. No model is involved: the match *is* the cited span, the same
draft always yields the same style findings, and C4 costs nothing to run on every segment.

Detectors come in two flavours, distinguished by what they can see:
  * segment detectors run per draft segment ("no more than two em-dashes per speaker turn")
  * draft detectors run once over the whole draft ("no more than one 'that said' per script")

A draft detector must look at the entire draft rather than accumulating across units, because a
resumed run starts partway through. Whole-draft evaluation at finalize time is correct regardless of
where the run resumed — an accumulator would quietly under-count.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable

from .findings import Finding, excerpt

log = logging.getLogger(__name__)

EM_DASH = "—"


class StyleCheck:
    """Applies the database-held style rule set to a draft."""

    key = "C4"

    def __init__(self, rules: list[Any]) -> None:
        self.pattern_rules: list[tuple[Any, re.Pattern[str]]] = []
        self.segment_detector_rules: list[Any] = []
        self.draft_detector_rules: list[Any] = []

        for rule in rules:
            if rule.detector:
                if rule.detector in SEGMENT_DETECTORS:
                    self.segment_detector_rules.append(rule)
                elif rule.detector in DRAFT_DETECTORS:
                    self.draft_detector_rules.append(rule)
                else:
                    # An unknown detector is a rule that silently checks nothing — say so.
                    log.warning(
                        "style rule %s names unknown detector %r; rule not applied",
                        rule.rule_id,
                        rule.detector,
                    )
                continue

            if not rule.pattern:
                log.warning("style rule %s has neither pattern nor detector; not applied", rule.rule_id)
                continue

            try:
                self.pattern_rules.append((rule, re.compile(rule.pattern, re.IGNORECASE)))
            except re.error as exc:
                # A bad regex is a data error. Name the rule and keep the other rules working.
                log.error("style rule %s has an invalid pattern: %s", rule.rule_id, exc)

    # --- the Check interface ------------------------------------------------

    def unit_count(self, ctx: Any) -> int:
        return len(ctx.draft_segments)

    def run_unit(self, ctx: Any, index: int) -> list[Finding]:
        segment = ctx.draft_segments[index]
        findings: list[Finding] = []

        for rule, pattern in self.pattern_rules:
            for match in pattern.finditer(segment.content):
                findings.append(_finding(rule, segment, match.group(0)))
                break  # one finding per rule per segment; the report cites the first occurrence

        for rule in self.segment_detector_rules:
            findings.extend(SEGMENT_DETECTORS[rule.detector](rule, segment))

        return findings

    def finalize(self, ctx: Any) -> list[Finding]:
        findings: list[Finding] = []
        for rule in self.draft_detector_rules:
            findings.extend(DRAFT_DETECTORS[rule.detector](rule, ctx.draft_segments))
        return findings


def _finding(rule: Any, segment: Any, span: str, message: str | None = None) -> Finding:
    return Finding(
        check="C4",
        severity=rule.severity,
        draft_excerpt=excerpt(segment.content) if segment else "",
        message=message or f'{rule.rule_text} Offending text: "{span.strip()}"',
        rule_id=rule.rule_id,
        draft_seq=segment.seq if segment else None,
        citations=[{"rule_id": rule.rule_id, "span": span.strip(), "severity": rule.severity}],
    )


# --- aggregate detectors ----------------------------------------------------


def em_dash_density(rule: Any, segment: Any) -> list[Finding]:
    """Rule 8: at most N em-dashes per speaker turn. `pattern` carries N."""
    try:
        limit = int(rule.pattern)
    except (TypeError, ValueError):
        log.warning("style rule %s: em_dash_density needs a numeric pattern", rule.rule_id)
        return []

    count = segment.content.count(EM_DASH)
    if count <= limit:
        return []

    return [
        _finding(
            rule,
            segment,
            EM_DASH,
            message=f"{rule.rule_text} This turn has {count} em-dashes (limit {limit}).",
        )
    ]


def repeat_phrase(rule: Any, segments: list[Any]) -> list[Finding]:
    """Rule 5: a phrase used more than once across the whole script.

    Counts over every segment, so the result does not depend on where a resumed run picked up.
    """
    if not rule.pattern:
        return []
    try:
        pattern = re.compile(rule.pattern, re.IGNORECASE)
    except re.error as exc:
        log.error("style rule %s has an invalid pattern: %s", rule.rule_id, exc)
        return []

    occurrences = [
        (segment, match.group(0))
        for segment in segments
        for match in pattern.finditer(segment.content)
    ]
    if len(occurrences) <= 1:
        return []

    first_segment, span = occurrences[0]
    seqs = sorted({s.seq for s, _ in occurrences})
    return [
        _finding(
            rule,
            first_segment,
            span,
            message=(
                f'{rule.rule_text} Used {len(occurrences)} times in this draft '
                f'(segments {", ".join(str(s) for s in seqs)}).'
            ),
        )
    ]


SEGMENT_DETECTORS: dict[str, Callable[[Any, Any], list[Finding]]] = {
    "em_dash_density": em_dash_density,
}

DRAFT_DETECTORS: dict[str, Callable[[Any, list[Any]], list[Finding]]] = {
    "repeat_phrase": repeat_phrase,
}
