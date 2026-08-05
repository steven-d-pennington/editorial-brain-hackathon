"""The Finding shape — what every check produces and the report renders (PRD §6)."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

# Ordered most severe first; `severity_rank` uses this for report ordering.
SEVERITIES = ("error", "warn", "info")

MAX_EXCERPT_CHARS = 240


def severity_rank(severity: str) -> int:
    try:
        return SEVERITIES.index(severity)
    except ValueError:
        return len(SEVERITIES)


def excerpt(text: str, limit: int = MAX_EXCERPT_CHARS) -> str:
    """Trim a draft passage for display, on a word boundary."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[:limit].rsplit(" ", 1)[0] + "…"


@dataclass(frozen=True)
class Finding:
    """One thing the editor should look at.

    Matches the PRD §6 finding shape, plus `draft_seq` — the position in the draft that triggered
    it. The PRD shape identifies *what* is wrong but not *where*, and an editor reading a report of
    twenty findings needs to be able to walk the draft in order.
    """

    check: str
    severity: str
    draft_excerpt: str
    message: str
    citations: list[dict[str, Any]] = field(default_factory=list)
    rule_id: int | None = None
    draft_seq: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "severity": self.severity,
            "draft_excerpt": self.draft_excerpt,
            "message": self.message,
            "citations": self.citations,
            "rule_id": self.rule_id,
            "draft_seq": self.draft_seq,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Finding":
        return cls(
            check=data["check"],
            severity=data["severity"],
            draft_excerpt=data.get("draft_excerpt", ""),
            message=data.get("message", ""),
            citations=data.get("citations") or [],
            rule_id=data.get("rule_id"),
            draft_seq=data.get("draft_seq"),
        )


def sort_findings(findings: list[Finding]) -> list[Finding]:
    """Severity first, then draft order — how an editor wants to read them."""
    return sorted(
        findings,
        key=lambda f: (severity_rank(f.severity), f.draft_seq if f.draft_seq is not None else 1 << 30, f.check),
    )


_ISSUE_STOPWORDS = frozenset(
    {
        "about", "because", "claim", "draft", "from", "have", "rather", "said", "says",
        "should", "that", "their", "there", "these", "they", "this", "those", "were", "with",
        "would",
    }
)


def consolidate_findings(findings: list[Finding]) -> list[Finding]:
    """Combine duplicate semantic fragments without discarding their provenance.

    C1 can emit twice when one repeated story spans adjacent speaker turns. C2 can emit twice when
    extraction splits one policy position into related claims in the same turn. Consolidation is
    deliberately narrow: C4 is never merged, distant C1 passages stay separate, and C2 claims need
    both the same draft position and shared substantive vocabulary.
    """
    groups: list[list[Finding]] = []
    for finding in sort_findings(findings):
        group = next((candidate for candidate in groups if _fits_issue(finding, candidate)), None)
        if group is None:
            groups.append([finding])
        else:
            group.append(finding)
    return sort_findings([_combine_issue(group) for group in groups])


def _fits_issue(finding: Finding, group: list[Finding]) -> bool:
    first = group[0]
    if finding.check != first.check or finding.severity != first.severity:
        return False
    if finding.check == "C1":
        if finding.draft_seq is None or not _citation_episodes(finding):
            return False
        return any(
            prior.draft_seq is not None
            and abs(finding.draft_seq - prior.draft_seq) <= 1
            and bool(_citation_episodes(finding) & _citation_episodes(prior))
            for prior in group
        )
    if finding.check == "C2":
        if finding.draft_seq is None or finding.draft_seq != first.draft_seq:
            return False
        new_terms = _draft_claim_terms(finding)
        return bool(new_terms) and any(len(new_terms & _draft_claim_terms(prior)) >= 2 for prior in group)
    return False


def _citation_episodes(finding: Finding) -> set[int]:
    return {
        int(citation["episode_id"])
        for citation in finding.citations
        if citation.get("episode_id") is not None
    }


def _draft_claim_terms(finding: Finding) -> set[str]:
    text = " ".join(str(citation.get("draft_claim") or "") for citation in finding.citations)
    return {
        _issue_stem(token)
        for token in re.findall(r"[a-z0-9]+", text.lower())
        if len(token) >= 4 and token not in _ISSUE_STOPWORDS
    }


def _issue_stem(token: str) -> str:
    """Normalize only simple English inflections used by issue vocabulary matching."""
    if token.endswith("ing") and len(token) > 6:
        return token[:-3]
    if token.endswith("s") and len(token) > 5:
        return token[:-1]
    return token


def _combine_issue(group: list[Finding]) -> Finding:
    if len(group) == 1:
        return group[0]
    first = group[0]
    citations: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for finding in group:
        for citation in finding.citations:
            identity = (
                citation.get("episode_id"),
                citation.get("segment_id"),
                citation.get("claim_id"),
                citation.get("draft_claim"),
                citation.get("rule_id"),
            )
            if identity not in seen:
                seen.add(identity)
                citations.append(citation)
    passages = list(dict.fromkeys(finding.draft_excerpt for finding in group if finding.draft_excerpt))
    unit = "draft passages" if first.check == "C1" else "draft claims"
    return Finding(
        check=first.check,
        severity=first.severity,
        draft_excerpt=excerpt(" | ".join(passages)),
        message=(
            f"{first.message} Consolidated {len(group)} related {unit} into one editorial issue; "
            "all source citations are attached."
        ),
        citations=citations,
        rule_id=first.rule_id,
        draft_seq=min(finding.draft_seq for finding in group if finding.draft_seq is not None),
    )
