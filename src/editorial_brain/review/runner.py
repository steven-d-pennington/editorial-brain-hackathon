"""The resumable review state machine (S1-05, FR7, FR10, ADR-003).

The contract, which is what the demo turns on: **kill this at any moment and restart it, and you get
the same findings as an uninterrupted run — none lost, none duplicated.**

That holds because of one property, and it is worth being explicit about where it lives. Each unit of
work is one draft segment for one check. When a unit finishes, its findings are appended and its
cursor advanced by a *single* SQL statement which is then committed (`CockroachRepository.checkpoint`).
There is no interval during which findings are stored but the cursor has not moved, or the cursor has
moved but findings are missing. A resume therefore reads a cursor that describes exactly the work
already recorded, and starts at the next unit.

Everything else here — the check ordering, the time budget, reclaiming a `running` row — is
bookkeeping around that one guarantee.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, Sequence

from ..chunking import build_segments
from ..config import Config
from ..script_parser import EpisodeMeta, parse_script
from .findings import Finding, consolidate_findings, sort_findings

log = logging.getLogger(__name__)

STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_COMPLETE = "complete"
STATUS_FAILED = "failed"


class Check(Protocol):
    key: str

    def unit_count(self, ctx: Any) -> int: ...
    def run_unit(self, ctx: Any, index: int) -> list[Finding]: ...
    def finalize(self, ctx: Any) -> list[Finding]: ...


@dataclass
class ReviewContext:
    """What a check gets to see."""

    episode_ref: str
    draft_meta: EpisodeMeta
    draft_segments: list[Any]
    repo: Any
    embedder: Any
    config: Config


@dataclass
class ReviewResult:
    run_id: str
    episode_ref: str
    status: str
    findings: list[Finding] = field(default_factory=list)
    checks_state: dict[str, Any] = field(default_factory=dict)
    resumed: bool = False
    units_processed: int = 0

    @property
    def complete(self) -> bool:
        return self.status == STATUS_COMPLETE

    def counts_by_severity(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for finding in self.findings:
            out[finding.severity] = out.get(finding.severity, 0) + 1
        return out


def initial_checks_state(keys: Sequence[str]) -> dict[str, Any]:
    return {key: {"status": STATUS_PENDING, "cursor": 0} for key in keys}


class AuditSink:
    """Routes LLM call records into `agent_audit_log`, tagged with the current run (FR9).

    Held by the LLM wrapper, which does not know about runs, while the runner sets `run_id` as soon
    as the run exists — so every model call made during a review is attributable to it.
    """

    def __init__(
        self,
        repo: Any,
        actor: str = "review-agent",
        observer: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.repo = repo
        self.actor = actor
        self.observer = observer
        self.run_id: str | None = None

    def __call__(self, record: dict[str, Any]) -> None:
        detail = dict(record)
        action = detail.pop("action", "llm_call")
        model = detail.pop("model", None)
        self.repo.write_audit(
            actor=self.actor, action=action, model=model, detail=detail, run_id=self.run_id
        )
        if self.observer is not None:
            try:
                self.observer(record)
            except Exception:  # noqa: BLE001 - telemetry must never fail editorial work
                log.warning("safe model telemetry update failed", exc_info=True)


class ReviewRunner:
    """Drives the checks over a draft, checkpointing after every unit."""

    def __init__(
        self,
        repo: Any,
        embedder: Any,
        config: Config,
        checks: Sequence[Check],
        *,
        remaining_ms: Callable[[], float] | None = None,
        audit_sink: AuditSink | None = None,
        progress_sink: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.repo = repo
        self.embedder = embedder
        self.config = config
        self.checks = list(checks)
        self._remaining_ms = remaining_ms
        self.audit_sink = audit_sink
        self.progress_sink = progress_sink

    # --- public API ---------------------------------------------------------

    def run(self, draft_text: str, episode_ref: str, *, script_key: str | None = None) -> ReviewResult:
        parsed = parse_script(draft_text, source_key=episode_ref)
        segments = build_segments(
            parsed, self.config.chunk_max_tokens, self.config.chunk_overlap_tokens
        )

        ctx = ReviewContext(
            episode_ref=episode_ref,
            draft_meta=parsed.meta,
            draft_segments=segments,
            repo=self.repo,
            embedder=self.embedder,
            config=self.config,
        )

        keys = [c.key for c in self.checks]
        run = self.repo.create_or_resume_run(episode_ref, initial_checks_state(keys))

        if self.audit_sink is not None:
            self.audit_sink.run_id = run.run_id

        # A check registered since this run started has no entry yet; give it one rather than
        # KeyError-ing on an old row.
        checks_state: dict[str, Any] = dict(run.checks_state or {})
        for key in keys:
            checks_state.setdefault(key, {"status": STATUS_PENDING, "cursor": 0})

        findings: list[Finding] = [Finding.from_dict(f) for f in (run.findings or [])]

        self.repo.write_audit(
            actor="review-agent",
            action="run_resumed" if run.resumed else "run_started",
            detail={
                "episode_ref": episode_ref,
                "script_key": script_key,
                "segments": len(segments),
                "checks": keys,
                "checks_state": checks_state,
                # Recorded so a finding set can always be explained by the thresholds that produced
                # it — thresholds are tunable config (ADR-004), and reports outlive the config.
                "thresholds": {
                    "c1_similarity": self.config.c1_similarity_threshold,
                    "c1_top_k": self.config.c1_top_k,
                    "c1_min_tokens": self.config.c1_min_tokens,
                    "c2_similarity": self.config.c2_similarity_threshold,
                    "c2_top_k": self.config.c2_top_k,
                },
            },
            run_id=run.run_id,
        )

        if run.resumed:
            log.info(
                "resuming run %s for %s from %s", run.run_id, episode_ref, _cursor_summary(checks_state)
            )

        units_processed = 0

        for check in self.checks:
            state = checks_state[check.key]
            if state.get("status") == STATUS_COMPLETE:
                log.info("check %s already complete; skipping", check.key)
                continue

            total = check.unit_count(ctx)
            cursor = int(state.get("cursor", 0))
            self._emit_progress(check.key, cursor, total, checks_state)

            while cursor < total:
                if self._out_of_time():
                    log.warning(
                        "time budget exhausted at %s unit %s/%s; parking run %s",
                        check.key, cursor, total, run.run_id,
                    )
                    self.repo.checkpoint(run.run_id, checks_state, (), STATUS_PENDING)
                    self.repo.write_audit(
                        actor="review-agent",
                        action="run_paused",
                        detail={"check": check.key, "cursor": cursor, "total": total},
                        run_id=run.run_id,
                    )
                    return ReviewResult(
                        run_id=run.run_id,
                        episode_ref=episode_ref,
                        status=STATUS_PENDING,
                        findings=sort_findings(findings),
                        checks_state=checks_state,
                        resumed=run.resumed,
                        units_processed=units_processed,
                    )

                new = check.run_unit(ctx, cursor)
                cursor += 1
                units_processed += 1
                checks_state[check.key] = {"status": STATUS_RUNNING, "cursor": cursor}

                # Findings and cursor move together, in one committed statement. This is the line
                # the resumability guarantee rests on.
                self.repo.checkpoint(
                    run.run_id, checks_state, [f.as_dict() for f in new], STATUS_RUNNING
                )
                findings.extend(new)
                self._emit_progress(check.key, cursor, total, checks_state)

            final = check.finalize(ctx)
            checks_state[check.key] = {"status": STATUS_COMPLETE, "cursor": total}
            self.repo.checkpoint(
                run.run_id, checks_state, [f.as_dict() for f in final], STATUS_RUNNING
            )
            findings.extend(final)
            self._emit_progress(check.key, total, total, checks_state)
            log.info("check %s complete: %s unit(s)", check.key, total)

        consolidated = consolidate_findings(findings)
        self.repo.write_audit(
            actor="review-agent",
            action="run_completed",
            detail={
                "episode_ref": episode_ref,
                "findings": len(consolidated),
                "raw_findings": len(findings),
                "units_processed": units_processed,
            },
            run_id=run.run_id,
        )
        # complete_run commits the terminal state and the audit row above in one transaction. Audit
        # written after the last checkpoint would otherwise be rolled back when Lambda closes the
        # database connection.
        self.repo.complete_run(
            run.run_id, checks_state, [finding.as_dict() for finding in consolidated]
        )

        return ReviewResult(
            run_id=run.run_id,
            episode_ref=episode_ref,
            status=STATUS_COMPLETE,
            findings=sort_findings(consolidated),
            checks_state=checks_state,
            resumed=run.resumed,
            units_processed=units_processed,
        )

    # --- internals ----------------------------------------------------------

    def _out_of_time(self) -> bool:
        """True when too little Lambda time remains to safely start another unit.

        Parking costs one extra invocation. Being killed mid-unit costs an in-flight Bedrock call and
        leaves the run row stale until the next attempt reclaims it — cheap versus confusing.
        """
        if self._remaining_ms is None:
            return False
        return self._remaining_ms() < self.config.time_budget_margin_ms

    def _emit_progress(
        self,
        check: str,
        cursor: int,
        total: int,
        checks_state: dict[str, Any],
    ) -> None:
        if self.progress_sink is None:
            return
        try:
            self.progress_sink(
                {
                    "check": check,
                    "cursor": cursor,
                    "total": total,
                    "checks_state": {key: dict(value) for key, value in checks_state.items()},
                }
            )
        except Exception:  # noqa: BLE001 - telemetry must never fail editorial work
            log.warning("safe review progress update failed", exc_info=True)


def _cursor_summary(checks_state: dict[str, Any]) -> str:
    return ", ".join(
        f"{key}={state.get('status')}@{state.get('cursor', 0)}" for key, state in sorted(checks_state.items())
    )
