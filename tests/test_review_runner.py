"""Review state machine tests (S1-05, S1-12, FR10, ADR-003).

The property under test, stated once: **kill the runner at any point, restart it, and the findings
are identical to an uninterrupted run — none lost, none duplicated.**
"""

from __future__ import annotations

import pytest
from conftest import FakeEmbedder, SemanticRepository
from editorial_brain.config import Config
from editorial_brain.review.findings import Finding
from editorial_brain.review.runner import (
    STATUS_COMPLETE,
    STATUS_PENDING,
    AuditSink,
    ReviewRunner,
    initial_checks_state,
)

DRAFT = """---
episode_id: 2000
show: SAMPLE
title: A Draft
---

**MAYA ORTIZ:** First turn of the draft, long enough to be its own segment in the review.

**THEO LINDQVIST:** Second turn of the draft, also long enough to stand alone here.

**PRIYA RAMAN:** Third turn of the draft, likewise long enough to be a separate segment.

**CAL WHITFIELD:** Fourth turn of the draft, and this one is long enough too.
"""


class Boom(RuntimeError):
    """A hard failure mid-unit — a crash, a timeout, a redeploy."""


class SpyCheck:
    """Emits one finding per unit, optionally exploding at a chosen unit."""

    def __init__(self, key: str, *, crash_at: int | None = None, finalize_findings: int = 0) -> None:
        self.key = key
        self.crash_at = crash_at
        self.finalize_findings = finalize_findings
        self.units_run: list[int] = []
        self.finalized = 0

    def unit_count(self, ctx) -> int:
        return len(ctx.draft_segments)

    def run_unit(self, ctx, index: int) -> list[Finding]:
        if self.crash_at is not None and index == self.crash_at:
            raise Boom(f"{self.key} died at unit {index}")
        self.units_run.append(index)
        return [
            Finding(
                check=self.key,
                severity="warn",
                draft_excerpt=ctx.draft_segments[index].content[:40],
                message=f"{self.key} finding at unit {index}",
                draft_seq=ctx.draft_segments[index].seq,
            )
        ]

    def finalize(self, ctx) -> list[Finding]:
        self.finalized += 1
        return [
            Finding(check=self.key, severity="info", draft_excerpt="", message=f"{self.key} aggregate {i}")
            for i in range(self.finalize_findings)
        ]


@pytest.fixture
def cfg() -> Config:
    return Config(embed_dim=8, chunk_max_tokens=512, chunk_overlap_tokens=64)


def _runner(repo, cfg, checks, **kw) -> ReviewRunner:
    return ReviewRunner(repo=repo, embedder=FakeEmbedder(dim=8), config=cfg, checks=checks, **kw)


def _keys(result):
    return sorted((f.check, f.draft_seq, f.message) for f in result.findings)


# --- happy path -------------------------------------------------------------


def test_runs_every_check_over_every_unit(cfg):
    repo = SemanticRepository()
    a, b = SpyCheck("C1"), SpyCheck("C4")
    result = _runner(repo, cfg, [a, b]).run(DRAFT, "draft-1")

    assert result.status == STATUS_COMPLETE
    assert a.units_run == [0, 1, 2, 3]
    assert b.units_run == [0, 1, 2, 3]
    assert len(result.findings) == 8


def test_marks_every_check_complete(cfg):
    repo = SemanticRepository()
    result = _runner(repo, cfg, [SpyCheck("C1"), SpyCheck("C4")]).run(DRAFT, "draft-1")
    assert all(s["status"] == STATUS_COMPLETE for s in result.checks_state.values())


def test_finalize_runs_once_per_check(cfg):
    repo = SemanticRepository()
    check = SpyCheck("C4", finalize_findings=2)
    result = _runner(repo, cfg, [check]).run(DRAFT, "draft-1")
    assert check.finalized == 1
    assert sum(1 for f in result.findings if "aggregate" in f.message) == 2


def test_findings_are_persisted_to_the_run(cfg):
    repo = SemanticRepository()
    result = _runner(repo, cfg, [SpyCheck("C1")]).run(DRAFT, "draft-1")
    stored = repo.get_run(result.run_id)
    assert stored.status == STATUS_COMPLETE
    assert len(stored.findings) == len(result.findings)


def test_checkpoints_after_every_unit(cfg):
    """Per-unit checkpointing is what bounds the work lost to a crash to a single segment."""
    repo = SemanticRepository()
    _runner(repo, cfg, [SpyCheck("C1")]).run(DRAFT, "draft-1")
    # 4 units + 1 per-check finalize + 1 terminal.
    assert repo.checkpoints == 6


def test_findings_are_sorted_for_the_editor(cfg):
    repo = SemanticRepository()
    result = _runner(repo, cfg, [SpyCheck("C1", finalize_findings=1)]).run(DRAFT, "draft-1")
    severities = [f.severity for f in result.findings]
    assert severities == sorted(severities, key=lambda s: ["error", "warn", "info"].index(s))


# --- resumability (FR10) ----------------------------------------------------


def test_resumed_run_matches_an_uninterrupted_run(cfg):
    """The headline guarantee, and the middle third of the demo video."""
    baseline = _runner(SemanticRepository(), cfg, [SpyCheck("C1"), SpyCheck("C4")]).run(DRAFT, "d")

    repo = SemanticRepository()
    with pytest.raises(Boom):
        _runner(repo, cfg, [SpyCheck("C1", crash_at=2), SpyCheck("C4")]).run(DRAFT, "d")

    resumed = _runner(repo, cfg, [SpyCheck("C1"), SpyCheck("C4")]).run(DRAFT, "d")

    assert resumed.resumed is True
    assert resumed.status == STATUS_COMPLETE
    assert _keys(resumed) == _keys(baseline)


def test_resume_does_not_duplicate_completed_work(cfg):
    repo = SemanticRepository()
    with pytest.raises(Boom):
        _runner(repo, cfg, [SpyCheck("C1", crash_at=3)]).run(DRAFT, "d")

    survivor = SpyCheck("C1")
    _runner(repo, cfg, [survivor]).run(DRAFT, "d")

    # Units 0-2 committed before the crash; only unit 3 remained.
    assert survivor.units_run == [3]


def test_findings_committed_before_a_crash_survive_it(cfg):
    repo = SemanticRepository()
    with pytest.raises(Boom):
        _runner(repo, cfg, [SpyCheck("C1", crash_at=2)]).run(DRAFT, "d")

    run_id = next(iter(repo.runs))
    assert len(repo.get_run(run_id).findings) == 2


def test_a_completed_check_is_skipped_entirely_on_resume(cfg):
    repo = SemanticRepository()
    with pytest.raises(Boom):
        _runner(repo, cfg, [SpyCheck("C1"), SpyCheck("C4", crash_at=1)]).run(DRAFT, "d")

    c1, c4 = SpyCheck("C1"), SpyCheck("C4")
    _runner(repo, cfg, [c1, c4]).run(DRAFT, "d")

    assert c1.units_run == [], "C1 finished before the crash and must not re-run"
    assert c4.units_run == [1, 2, 3]


def test_crash_during_finalize_is_survivable(cfg):
    """finalize runs after the last unit; a crash there must not lose the units' findings."""
    class FinalizeBoom(SpyCheck):
        def finalize(self, ctx):
            raise Boom("died in finalize")

    repo = SemanticRepository()
    with pytest.raises(Boom):
        _runner(repo, cfg, [FinalizeBoom("C1")]).run(DRAFT, "d")

    run_id = next(iter(repo.runs))
    assert len(repo.get_run(run_id).findings) == 4

    resumed = _runner(repo, cfg, [SpyCheck("C1")]).run(DRAFT, "d")
    assert len(resumed.findings) == 4, "the completed units must not be re-run"


def test_a_different_draft_gets_its_own_run(cfg):
    repo = SemanticRepository()
    first = _runner(repo, cfg, [SpyCheck("C1")]).run(DRAFT, "draft-a")
    second = _runner(repo, cfg, [SpyCheck("C1")]).run(DRAFT, "draft-b")
    assert first.run_id != second.run_id
    assert second.resumed is False


def test_a_completed_run_is_not_resumed(cfg):
    """A finished review re-invoked starts fresh rather than adopting the complete run."""
    repo = SemanticRepository()
    first = _runner(repo, cfg, [SpyCheck("C1")]).run(DRAFT, "d")
    second = _runner(repo, cfg, [SpyCheck("C1")]).run(DRAFT, "d")
    assert second.run_id != first.run_id
    assert second.resumed is False


def test_a_check_added_after_the_run_started_gets_state(cfg):
    repo = SemanticRepository()
    with pytest.raises(Boom):
        _runner(repo, cfg, [SpyCheck("C1", crash_at=1)]).run(DRAFT, "d")

    # C2 did not exist when the run began — it must not KeyError on the old row.
    result = _runner(repo, cfg, [SpyCheck("C1"), SpyCheck("C2")]).run(DRAFT, "d")
    assert result.checks_state["C2"]["status"] == STATUS_COMPLETE


# --- time budget (ADR-003) --------------------------------------------------


def test_run_parks_when_time_runs_short(cfg):
    repo = SemanticRepository()
    check = SpyCheck("C1")
    calls = {"n": 0}

    def remaining_ms() -> float:
        calls["n"] += 1
        return 1e9 if calls["n"] <= 2 else 0.0

    result = _runner(repo, cfg, [check], remaining_ms=remaining_ms).run(DRAFT, "d")

    assert result.status == STATUS_PENDING
    assert check.units_run == [0, 1]
    assert repo.get_run(result.run_id).status == STATUS_PENDING


def test_a_parked_run_resumes_where_it_stopped(cfg):
    repo = SemanticRepository()
    calls = {"n": 0}

    def remaining_ms() -> float:
        calls["n"] += 1
        return 1e9 if calls["n"] <= 2 else 0.0

    parked = _runner(repo, cfg, [SpyCheck("C1")], remaining_ms=remaining_ms).run(DRAFT, "d")
    assert parked.status == STATUS_PENDING

    check = SpyCheck("C1")
    finished = _runner(repo, cfg, [check]).run(DRAFT, "d")

    assert check.units_run == [2, 3]
    assert finished.status == STATUS_COMPLETE
    assert len(finished.findings) == 4


def test_unlimited_time_when_no_clock_is_supplied(cfg):
    repo = SemanticRepository()
    assert _runner(repo, cfg, [SpyCheck("C1")]).run(DRAFT, "d").status == STATUS_COMPLETE


def test_margin_is_respected(cfg):
    """Parking is triggered by the configured margin, not by hitting zero."""
    repo = SemanticRepository()
    cfg = Config(embed_dim=8, time_budget_margin_ms=30_000)
    result = _runner(repo, cfg, [SpyCheck("C1")], remaining_ms=lambda: 29_999).run(DRAFT, "d")
    assert result.status == STATUS_PENDING


# --- audit (FR9) ------------------------------------------------------------


def test_run_start_and_completion_are_audited(cfg):
    repo = SemanticRepository()
    _runner(repo, cfg, [SpyCheck("C1")]).run(DRAFT, "d")
    actions = [a["action"] for a in repo.audit]
    assert "run_started" in actions
    assert "run_completed" in actions


def test_terminal_audit_is_written_before_the_committing_completion(cfg):
    events: list[str] = []

    class OrderedRepo(SemanticRepository):
        def write_audit(self, actor, action, model=None, detail=None, run_id=None):
            super().write_audit(actor, action, model, detail, run_id)
            events.append(f"audit:{action}")

        def complete_run(self, run_id, checks_state, findings):
            events.append("complete_run")
            super().complete_run(run_id, checks_state, findings)

    _runner(OrderedRepo(), cfg, [SpyCheck("C1")]).run(DRAFT, "d")
    assert events[-2:] == ["audit:run_completed", "complete_run"]


def test_terminal_completion_persists_consolidated_findings(cfg):
    class DuplicateC1(SpyCheck):
        def run_unit(self, ctx, index):
            if index > 1:
                return []
            return [
                Finding(
                    check="C1",
                    severity="error",
                    draft_excerpt=ctx.draft_segments[index].content,
                    message="Repeated episode 1004.",
                    draft_seq=ctx.draft_segments[index].seq,
                    citations=[{"episode_id": 1004, "segment_id": f"source-{index}"}],
                )
            ]

    repo = SemanticRepository()
    result = _runner(repo, cfg, [DuplicateC1("C1")]).run(DRAFT, "d")
    stored = repo.get_run(result.run_id)
    assert len(result.findings) == len(stored.findings) == 1
    completed = next(a for a in repo.audit if a["action"] == "run_completed")
    assert completed["detail"]["raw_findings"] == 2
    assert completed["detail"]["findings"] == 1


def test_resume_is_audited_distinctly(cfg):
    repo = SemanticRepository()
    with pytest.raises(Boom):
        _runner(repo, cfg, [SpyCheck("C1", crash_at=1)]).run(DRAFT, "d")
    repo.audit.clear()
    _runner(repo, cfg, [SpyCheck("C1")]).run(DRAFT, "d")
    assert repo.audit[0]["action"] == "run_resumed"


def test_thresholds_are_recorded_so_findings_stay_explainable(cfg):
    """Thresholds are tunable config; reports outlive the config that produced them (ADR-004)."""
    repo = SemanticRepository()
    _runner(repo, cfg, [SpyCheck("C1")]).run(DRAFT, "d")
    start = next(a for a in repo.audit if a["action"] == "run_started")
    assert start["detail"]["thresholds"]["c1_similarity"] == cfg.c1_similarity_threshold
    assert start["detail"]["thresholds"]["c2_top_k"] == cfg.c2_top_k


def test_parking_is_audited(cfg):
    repo = SemanticRepository()
    _runner(repo, cfg, [SpyCheck("C1")], remaining_ms=lambda: 0.0).run(DRAFT, "d")
    assert any(a["action"] == "run_paused" for a in repo.audit)


def test_audit_sink_is_bound_to_the_run(cfg):
    """Model calls made during a review must be attributable to it."""
    repo = SemanticRepository()
    sink = AuditSink(repo)
    result = _runner(repo, cfg, [SpyCheck("C1")], audit_sink=sink).run(DRAFT, "d")
    assert sink.run_id == result.run_id

    sink({"action": "claim_extraction", "model": "m", "input_tokens": 5})
    assert repo.audit[-1]["run_id"] == result.run_id
    assert repo.audit[-1]["action"] == "claim_extraction"
    assert repo.audit[-1]["detail"]["input_tokens"] == 5


def test_audit_sink_notifies_safe_telemetry_observer(cfg):
    repo = SemanticRepository()
    observed = []
    sink = AuditSink(repo, observer=observed.append)
    result = _runner(repo, cfg, [SpyCheck("C1")], audit_sink=sink).run(DRAFT, "d")

    record = {"action": "claim_extraction", "model": "m", "input_tokens": 5}
    sink(record)

    assert observed == [record]
    assert repo.audit[-1]["run_id"] == result.run_id


def test_telemetry_observer_failure_never_fails_a_model_audit(cfg):
    repo = SemanticRepository()

    def fail(_record):
        raise RuntimeError("telemetry unavailable")

    sink = AuditSink(repo, observer=fail)
    result = _runner(repo, cfg, [SpyCheck("C1")], audit_sink=sink).run(DRAFT, "d")
    sink({"action": "claim_extraction", "model": "m"})

    assert repo.audit[-1]["run_id"] == result.run_id


def test_progress_sink_receives_per_unit_committed_progress(cfg):
    repo = SemanticRepository()
    progress = []
    _runner(repo, cfg, [SpyCheck("C1")], progress_sink=progress.append).run(DRAFT, "d")

    assert [(event["cursor"], event["total"]) for event in progress] == [
        (0, 4),
        (1, 4),
        (2, 4),
        (3, 4),
        (4, 4),
        (4, 4),
    ]
    assert progress[-1]["checks_state"]["C1"]["status"] == STATUS_COMPLETE


# --- misc -------------------------------------------------------------------


def test_initial_state_shape():
    assert initial_checks_state(["C1", "C2"]) == {
        "C1": {"status": "pending", "cursor": 0},
        "C2": {"status": "pending", "cursor": 0},
    }


def test_severity_counts(cfg):
    repo = SemanticRepository()
    result = _runner(repo, cfg, [SpyCheck("C1", finalize_findings=2)]).run(DRAFT, "d")
    assert result.counts_by_severity() == {"warn": 4, "info": 2}


def test_check_with_no_units_completes(cfg):
    class Empty(SpyCheck):
        def unit_count(self, ctx):
            return 0

    repo = SemanticRepository()
    result = _runner(repo, cfg, [Empty("C1")]).run(DRAFT, "d")
    assert result.status == STATUS_COMPLETE
    assert result.checks_state["C1"]["status"] == STATUS_COMPLETE
