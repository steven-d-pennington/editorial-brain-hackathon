"""The review agent: reads a draft against the archive and reports what it finds.

Structure:
    findings.py       the Finding shape every check produces (PRD §6)
    continuity.py     C1 — has the show covered this before?
    contradiction.py  C2 — does this conflict with something the show asserted?
    style.py          C4 — does this violate the house style rules?
    runner.py         the resumable state machine that drives them (FR10, ADR-003)
    report.py         findings -> JSON and markdown (FR7)

C3 (character consistency) is a Sprint 2 item and the first pre-authorized scope cut (PRD §11). The
runner takes its checks as a list, so adding it is a registration, not a restructure.
"""

from .findings import Finding, SEVERITIES, severity_rank
from .runner import ReviewResult, ReviewRunner, initial_checks_state

__all__ = [
    "Finding",
    "SEVERITIES",
    "severity_rank",
    "ReviewResult",
    "ReviewRunner",
    "initial_checks_state",
]
