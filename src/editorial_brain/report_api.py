"""Read-only report projection for the local demo and a future Lambda/API boundary.

The API deliberately projects persisted review data instead of exposing database rows directly.
That projection is where FR9a honesty and redaction live: citations and run-level audit records are
shown when present, while candidate rankings, code revision, and reviewer disposition remain
explicitly unavailable until the review pipeline actually records them.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from .review.findings import severity_rank
from .review.report import summarize_findings

SCHEMA_VERSION = "2026-07-30"
MAX_RUNS = 100
_RUN_PATH = re.compile(r"^/api/runs/([^/]+)$")

# Public trace data is opt-in by field. A future database migration may add protected source text,
# private actor identity, or internal rationale to these objects; copying a mapping wholesale would
# expose that new field without a corresponding public-contract review.
_CHECK_KEYS = frozenset({"C1", "C2", "C4"})
_THRESHOLD_KEYS = frozenset(
    {
        "c1_similarity",
        "c1_similarity_threshold",
        "c1_top_k",
        "c1_min_tokens",
        "c2_similarity",
        "c2_similarity_threshold",
        "c2_top_k",
    }
)
_CONFIG_INT_KEYS = frozenset(
    {
        "c1_top_k",
        "c1_min_tokens",
        "c2_top_k",
        "embed_dim",
        "chunk_max_tokens",
        "chunk_overlap_tokens",
        "max_claims_per_segment",
        "claim_min_tokens",
        "max_tokens",
    }
)
_CONFIG_NUMBER_KEYS = frozenset(
    {
        "c1_similarity",
        "c1_similarity_threshold",
        "c2_similarity",
        "c2_similarity_threshold",
        "temperature",
    }
)
_CONFIG_VERSION_KEYS = frozenset(
    {
        "embed_model_id",
        "model_id",
        "extraction_model_id",
        "adjudication_model_id",
        "claim_policy_version",
        "policy_version",
    }
)
_CONFIG_INT_BOUNDS = {
    "c1_top_k": (1, 100),
    "c1_min_tokens": (1, 10_000),
    "c2_top_k": (1, 100),
    "embed_dim": (1, 100_000),
    "chunk_max_tokens": (1, 100_000),
    "chunk_overlap_tokens": (0, 100_000),
    "max_claims_per_segment": (1, 10_000),
    "claim_min_tokens": (1, 10_000),
    "max_tokens": (1, 1_000_000),
}
_CONFIG_NUMBER_BOUNDS = {
    "c1_similarity": (-1.0, 1.0),
    "c1_similarity_threshold": (-1.0, 1.0),
    "c2_similarity": (-1.0, 1.0),
    "c2_similarity_threshold": (-1.0, 1.0),
    "temperature": (0.0, 2.0),
}


class ReportSource(Protocol):
    """Minimum storage interface needed by the anonymous read model."""

    source_kind: str

    def list_runs(self, limit: int = 50) -> Sequence[Mapping[str, Any]]: ...

    def get_run(self, run_id: str) -> Mapping[str, Any] | None: ...

    def list_audit_events(self, run_id: str) -> Sequence[Mapping[str, Any]]: ...


@dataclass(frozen=True)
class ApiResponse:
    status: int
    body: dict[str, Any] | None
    headers: Mapping[str, str]


class FileReportSource:
    """Synthetic, local-only source used by the browser fixture and tests."""

    source_kind = "fixture"

    def __init__(
        self,
        path: str | Path,
        *,
        visible_run_ids: Callable[[], Sequence[str]] | None = None,
    ) -> None:
        self.path = Path(path)
        self._visible_run_ids = visible_run_ids
        self._payload = json.loads(self.path.read_text(encoding="utf-8"))
        runs = self._payload.get("runs")
        if not isinstance(runs, list):
            raise ValueError(f"{self.path} must contain a 'runs' list")

    def list_runs(self, limit: int = 50) -> Sequence[Mapping[str, Any]]:
        visible = self._visible_ids()
        runs = sorted(
            (
                run
                for run in self._payload["runs"]
                if visible is None or str(run.get("run_id")) in visible
            ),
            key=lambda run: str(run.get("started_at") or ""),
            reverse=True,
        )
        return runs[:limit]

    def get_run(self, run_id: str) -> Mapping[str, Any] | None:
        visible = self._visible_ids()
        if visible is not None and run_id not in visible:
            return None
        return next((run for run in self._payload["runs"] if run.get("run_id") == run_id), None)

    def list_audit_events(self, run_id: str) -> Sequence[Mapping[str, Any]]:
        run = self.get_run(run_id)
        return list(run.get("audit", [])) if run else []

    def _visible_ids(self) -> set[str] | None:
        if self._visible_run_ids is None:
            return None
        return {str(run_id) for run_id in self._visible_run_ids()}


class EmptyReportSource:
    """Fail-closed public source used when no demo run has been allowlisted."""

    source_kind = "cockroachdb"

    def list_runs(self, limit: int = 50) -> Sequence[Mapping[str, Any]]:
        del limit
        return []

    def get_run(self, run_id: str) -> Mapping[str, Any] | None:
        del run_id
        return None

    def list_audit_events(self, run_id: str) -> Sequence[Mapping[str, Any]]:
        del run_id
        return []


class CockroachReportSource:
    """SELECT-only CockroachDB implementation for the future report Lambda.

    This class accepts an existing connection so connection/secret ownership stays at the adapter
    boundary. It performs no writes and requires only SELECT on ``review_runs`` and
    ``agent_audit_log``.
    """

    source_kind = "cockroachdb"

    def __init__(self, conn: Any, allowed_run_ids: Sequence[str]) -> None:
        self.conn = conn
        self.allowed_run_ids = tuple(str(uuid.UUID(run_id)) for run_id in allowed_run_ids)

    def list_runs(self, limit: int = 50) -> Sequence[Mapping[str, Any]]:
        if not self.allowed_run_ids:
            return []
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT run_id, episode_ref, started_at, updated_at, status, checks_state, findings
                FROM review_runs
                WHERE run_id = ANY(%s::UUID[])
                ORDER BY started_at DESC
                LIMIT %s
                """,
                (list(self.allowed_run_ids), min(max(int(limit), 1), MAX_RUNS)),
            )
            return [_run_row(row) for row in cur.fetchall()]

    def get_run(self, run_id: str) -> Mapping[str, Any] | None:
        if run_id not in self.allowed_run_ids:
            return None
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT run_id, episode_ref, started_at, updated_at, status, checks_state, findings
                FROM review_runs
                WHERE run_id = %s
                """,
                (run_id,),
            )
            row = cur.fetchone()
        return _run_row(row) if row else None

    def list_audit_events(self, run_id: str) -> Sequence[Mapping[str, Any]]:
        if run_id not in self.allowed_run_ids:
            return []
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT log_id, ts, actor, action, model, detail
                FROM agent_audit_log
                WHERE run_id = %s
                ORDER BY ts, log_id
                """,
                (run_id,),
            )
            return [
                {
                    "event_id": str(row[0]),
                    "timestamp": _json_scalar(row[1]),
                    "actor": row[2],
                    "action": row[3],
                    "model": row[4],
                    "detail": _json_value(row[5], {}),
                }
                for row in cur.fetchall()
            ]


class ReportApi:
    """HTTP-agnostic handler for the two approved public read routes."""

    def __init__(self, source: ReportSource) -> None:
        self.source = source

    def handle(self, method: str, target: str) -> ApiResponse:
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        }
        method = method.upper()
        path = urlsplit(target).path.rstrip("/") or "/"

        if method == "OPTIONS":
            return ApiResponse(204, None, headers)
        if method != "GET":
            return ApiResponse(
                405,
                _envelope(error={"code": "method_not_allowed", "message": "The demo API is read-only."}),
                {**headers, "Allow": "GET, OPTIONS"},
            )

        if path == "/api/runs":
            runs = [self._run_summary(run) for run in self.source.list_runs(limit=50)]
            return ApiResponse(200, _envelope(data={"runs": runs, "source": self._source_info()}), headers)

        match = _RUN_PATH.fullmatch(path)
        if not match:
            return ApiResponse(404, _envelope(error={"code": "not_found", "message": "Route not found."}), headers)

        run_id = match.group(1)
        try:
            run_id = str(uuid.UUID(run_id))
        except ValueError:
            return ApiResponse(
                400,
                _envelope(error={"code": "invalid_run_id", "message": "run_id must be a UUID."}),
                headers,
            )

        run = self.source.get_run(run_id)
        if run is None:
            return ApiResponse(
                404,
                _envelope(error={"code": "run_not_found", "message": "Review run not found."}),
                headers,
            )
        return ApiResponse(200, _envelope(data={"run": self._run_detail(run)}), headers)

    def _run_summary(self, run: Mapping[str, Any]) -> dict[str, Any]:
        findings = _finding_dicts(run.get("findings"))
        summary_findings = [_sanitize_finding_base(finding) for finding in findings]
        status = run.get("status")
        return {
            "run_id": _sanitize_uuid(run.get("run_id")) or "",
            "episode_ref": _bounded_text(run.get("episode_ref"), 240) or "Untitled review",
            "draft_title": _bounded_text(run.get("draft_title"), 240),
            "status": (
                status
                if isinstance(status, str)
                and status in {"pending", "running", "complete", "failed"}
                else "unknown"
            ),
            "started_at": _sanitize_timestamp(run.get("started_at")),
            "updated_at": _sanitize_timestamp(run.get("updated_at")),
            "resumed": bool(run.get("resumed", False)),
            "summary": summarize_findings(summary_findings),
            # C2 completeness requires a matching public audit event, which the bounded list
            # projection intentionally does not load. Do not guess from finding JSON alone.
            "trace_status": "detail_required",
        }

    def _run_detail(self, run: Mapping[str, Any]) -> dict[str, Any]:
        raw_audit = self.source.list_audit_events(str(run["run_id"]))
        audit = [_sanitize_audit_event(event) for event in raw_audit]
        findings = sorted(
            _finding_dicts(run.get("findings")),
            key=lambda finding: (
                severity_rank(str(finding.get("severity", ""))),
                finding.get("draft_seq") if finding.get("draft_seq") is not None else 1 << 30,
                str(finding.get("check", "")),
            ),
        )
        projected = [self._finding(finding, audit) for finding in findings]
        resumed = bool(run.get("resumed", False)) or any(
            event.get("action") == "run_resumed" for event in audit
        )
        return {
            **self._run_summary({**dict(run), "resumed": resumed}),
            "checks_state": _sanitize_checks_state(run.get("checks_state")),
            "findings": projected,
            "audit": audit,
            "source": self._source_info(),
            "trace_status": _trace_status(findings, audit),
        }

    def _source_info(self) -> dict[str, str]:
        return {
            "kind": self.source.source_kind,
            "evidence_status": "source_not_live",
            "notice": (
                "Synthetic local fixture; this is not deployed or live hackathon evidence."
                if self.source.source_kind == "fixture"
                else "Read-only allowlisted database projection; deployment must be verified separately."
            ),
        }

    def _finding(self, finding: Mapping[str, Any], audit: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        base = _sanitize_finding_base(finding)
        check = base["check"]
        citations = [
            _sanitize_citation(citation)
            for citation in (
                finding.get("citations", [])[:100]
                if isinstance(finding.get("citations"), list)
                else []
            )
            if isinstance(citation, Mapping)
        ]
        relevant_audit = _relevant_audit(check, audit)
        thresholds = _thresholds_for(check, audit)
        raw_trace = finding.get("trace") if isinstance(finding.get("trace"), Mapping) else {}
        candidates = raw_trace.get("candidates") if isinstance(raw_trace, Mapping) else None
        review = finding.get("review") if isinstance(finding.get("review"), Mapping) else None
        versioned = _sanitize_versioned_trace(finding)
        projected_candidates = (
            versioned["candidates"]
            if versioned is not None
            else [
                _sanitize_candidate(candidate)
                for candidate in candidates or []
                if isinstance(candidate, Mapping)
            ]
        )
        candidate_status = (
            "not_applicable"
            if check == "C4"
            else "available"
            if projected_candidates
            else "unavailable"
        )
        direct_decision = _versioned_decision_complete(check, versioned, relevant_audit)

        limitations: list[str] = []
        if versioned is not None:
            if not _source_evidence_complete(check, finding, citations, versioned):
                limitations.append(
                    "The exact selected source locator and bounded citation are incomplete."
                )
            if not direct_decision:
                limitations.append(
                    "The decision rationale or its inspectable audit linkage is incomplete."
                )
            if not _configuration_complete(
                check, versioned["configuration"], versioned
            ):
                limitations.append("The relevant safe finding configuration is incomplete.")
            if not _clean_revision_complete(versioned["code_revision"]):
                limitations.append("A full clean producing Git revision is unavailable.")
            if not versioned["evidence_ref"]:
                limitations.append("No safe redacted evidence reference is available.")
            if not _review_complete(versioned["review"]):
                limitations.append(
                    "Reviewer disposition, role, timestamp, or resolution context is incomplete."
                )
        else:
            if check == "C4" and not _sanitize_version(raw_trace.get("policy_or_rule_version")):
                limitations.append(
                    "The applied style rule version and selection rationale were not persisted."
                )
            elif candidate_status == "unavailable":
                limitations.append(
                    "Ordered retrieval candidates and selection ranks were not persisted for this finding."
                )
            if not relevant_audit and check == "C2":
                limitations.append(
                    "No safe model audit event is available for this contradiction finding."
                )
            elif relevant_audit:
                limitations.append(
                    "Audit evidence is run-level and is not directly linked to this finding."
                )
            if not _sanitize_code_revision(raw_trace.get("code_revision")):
                limitations.append("The producing Git revision was not recorded with this finding.")
            if review is None:
                limitations.append("Reviewer disposition is not implemented for this run.")

        decision_kind = {
            "C1": "vector_threshold",
            "C2": "model_adjudication",
            "C4": "deterministic_rule",
        }.get(check, "unknown")
        decision_status = (
            "run_level_only"
            if relevant_audit
            else "deterministic_rule_only"
            if check == "C4" and finding.get("rule_id") is not None
            else "run_configuration_only"
            if check == "C1" and thresholds
            else "unavailable"
        )

        return {
            **base,
            "citations": citations,
            "trace": {
                "status": _finding_trace_status(finding, relevant_audit),
                "candidate_set": {
                    "status": candidate_status,
                    "items": projected_candidates,
                    **(
                        {"considered_count": versioned["considered_candidate_count"]}
                        if versioned is not None
                        and versioned["considered_candidate_count"] is not None
                        else {}
                    ),
                },
                "decision": {
                    "kind": decision_kind,
                    "status": "direct" if direct_decision else decision_status,
                    "events": relevant_audit,
                    "policy_or_rule_version": (
                        versioned["policy_or_rule_version"]
                        if versioned is not None
                        else _sanitize_version(raw_trace.get("policy_or_rule_version"))
                    ),
                    "selection_rationale_code": (
                        versioned["selection_rationale_code"]
                        if versioned is not None
                        else _sanitize_version(raw_trace.get("selection_rationale_code"))
                    ),
                    **(versioned["decision"] if versioned is not None else {}),
                },
                "configuration": {
                    "status": (
                        "finding_level"
                        if versioned is not None and versioned["configuration"]
                        else "run_level_only"
                        if thresholds
                        else "unavailable"
                    ),
                    "values": versioned["configuration"] if versioned is not None else thresholds,
                },
                "code_revision": (
                    versioned["code_revision"]
                    if versioned is not None
                    else _sanitize_code_revision(raw_trace.get("code_revision"))
                ),
                "evidence_ref": (
                    versioned["evidence_ref"]
                    if versioned is not None
                    else _sanitize_evidence_ref(raw_trace.get("evidence_ref"))
                ),
                "reviewer_disposition": (
                    versioned["review"]
                    if versioned is not None
                    else _sanitize_reviewer_disposition(review)
                    if review is not None
                    else {"status": "unavailable", "history": []}
                ),
                "limitations": limitations,
            },
        }


def _envelope(*, data: Any = None, error: Any = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    if error is not None:
        payload["error"] = error
    else:
        payload["data"] = data
    return payload


def _run_row(row: Sequence[Any]) -> dict[str, Any]:
    return {
        "run_id": str(row[0]),
        "episode_ref": row[1],
        "started_at": _json_scalar(row[2]),
        "updated_at": _json_scalar(row[3]),
        "status": row[4],
        "checks_state": _json_value(row[5], {}),
        "findings": _json_value(row[6], []),
    }


def _finding_dicts(value: Any) -> list[dict[str, Any]]:
    findings = _json_value(value, [])
    if not isinstance(findings, list):
        return []
    return [dict(finding) for finding in findings if isinstance(finding, Mapping)]


def _sanitize_finding_base(finding: Mapping[str, Any]) -> dict[str, Any]:
    check = finding.get("check")
    severity = finding.get("severity")
    return {
        "finding_id": _sanitize_uuid(finding.get("finding_id")),
        "check": check if isinstance(check, str) and check in _CHECK_KEYS else "unknown",
        "severity": (
            severity
            if isinstance(severity, str) and severity in {"error", "warn", "info"}
            else "info"
        ),
        "draft_excerpt": _bounded_text(finding.get("draft_excerpt"), 1_000) or "",
        "message": _bounded_text(finding.get("message"), 2_000) or "",
        "draft_seq": _bounded_int(finding.get("draft_seq")),
        "rule_id": _bounded_int(finding.get("rule_id")),
    }


def _bounded_text(value: Any, limit: int) -> str | None:
    return value if isinstance(value, str) and 0 < len(value) <= limit else None


def _bounded_int(value: Any, minimum: int = 0, maximum: int = 10_000_000) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and minimum <= value <= maximum:
        return value
    return None


def _bounded_number(
    value: Any, minimum: float = -1.0, maximum: float = 1.0
) -> int | float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        if minimum <= number <= maximum:
            return value
    return None


def _put_if_present(target: dict[str, Any], key: str, value: Any) -> None:
    if value is not None:
        target[key] = value


def _sanitize_citation(citation: Mapping[str, Any]) -> dict[str, Any]:
    projected: dict[str, Any] = {}
    for key in ("episode_id", "seq", "rule_id"):
        _put_if_present(projected, key, _bounded_int(citation.get(key)))
    for key in ("segment_id", "claim_id"):
        _put_if_present(projected, key, _sanitize_uuid(citation.get(key)))
    for key, limit in (
        ("episode_title", 200),
        ("speaker", 120),
        ("quote", 600),
        ("prior_claim", 600),
        ("draft_claim", 600),
        ("span", 600),
    ):
        _put_if_present(projected, key, _bounded_text(citation.get(key), limit))
    _put_if_present(projected, "similarity", _bounded_number(citation.get("similarity")))
    _put_if_present(
        projected,
        "adjudication_confidence",
        _bounded_number(citation.get("adjudication_confidence"), 0.0, 1.0),
    )
    stance = citation.get("stance")
    if isinstance(stance, str) and stance in {"asserted", "speculated", "retracted"}:
        projected["stance"] = stance
    severity = citation.get("severity")
    if isinstance(severity, str) and severity in {"error", "warn", "info"}:
        projected["severity"] = severity
    return projected


def _sanitize_reviewer_disposition(review: Mapping[str, Any]) -> dict[str, Any]:
    projected: dict[str, Any] = {}
    status = _sanitize_version(review.get("status"))
    if status is not None and len(status) <= 32:
        projected["status"] = status
    disposition = review.get("disposition")
    if isinstance(disposition, str) and disposition in {
        "open",
        "accepted",
        "dismissed",
        "resolved",
    }:
        projected["disposition"] = disposition
    _put_if_present(projected, "occurred_at", _bounded_text(review.get("occurred_at"), 64))
    _put_if_present(projected, "resolution_code", _sanitize_version(review.get("resolution_code")))
    _put_if_present(projected, "safe_context", _bounded_text(review.get("safe_context"), 600))
    role = review.get("actor_role", review.get("reviewer_role"))
    safe_role = _sanitize_version(role)
    if safe_role is not None and len(safe_role) <= 64:
        projected["actor_role"] = safe_role
    actor_id = review.get("actor_id", review.get("reviewer_id"))
    safe_actor_id = _sanitize_version(actor_id)
    if safe_actor_id is not None and len(safe_actor_id) <= 64:
        projected["actor_id"] = safe_actor_id
    history = review.get("history")
    projected_history = [
        _sanitize_review_event(event)
        for event in (history[:100] if isinstance(history, list) else [])
        if isinstance(event, Mapping)
    ]
    projected["history"] = [event for event in projected_history if event]
    dated_history = [
        event for event in projected["history"] if event.get("occurred_at")
    ]
    if dated_history:
        latest = max(dated_history, key=lambda event: _timestamp_epoch(event["occurred_at"]))
        for key in (
            "disposition",
            "occurred_at",
            "resolution_code",
            "safe_context",
            "actor_role",
            "actor_id",
        ):
            if key in latest:
                projected[key] = latest[key]
            else:
                projected.pop(key, None)
    return projected


def _sanitize_review_event(event: Mapping[str, Any]) -> dict[str, Any]:
    projected = _sanitize_reviewer_disposition({**event, "history": []})
    _put_if_present(projected, "event_id", _sanitize_uuid(event.get("event_id")))
    projected.pop("history", None)
    return projected


def _sanitize_candidate(candidate: Mapping[str, Any]) -> dict[str, Any]:
    projected: dict[str, Any] = {}
    for key in ("rank", "episode_id", "seq", "rule_id"):
        _put_if_present(projected, key, _bounded_int(candidate.get(key)))
    for key in ("segment_id", "claim_id"):
        _put_if_present(projected, key, _sanitize_uuid(candidate.get(key)))
    for key, limit in (
        ("episode_title", 200),
        ("speaker", 120),
        ("citation_excerpt", 600),
    ):
        _put_if_present(projected, key, _bounded_text(candidate.get(key), limit))
    source_kind = candidate.get("source_kind")
    if isinstance(source_kind, str) and source_kind in {"segment", "claim", "rule"}:
        projected["source_kind"] = source_kind
    verdict = candidate.get("verdict")
    if isinstance(verdict, str) and verdict in {"consistent", "contradiction", "unrelated"}:
        projected["verdict"] = verdict
    if isinstance(candidate.get("selected"), bool):
        projected["selected"] = candidate["selected"]
    _put_if_present(projected, "policy_version", _sanitize_version(candidate.get("policy_version")))
    _put_if_present(
        projected,
        "selection_rationale_code",
        _sanitize_version(candidate.get("selection_rationale_code")),
    )
    score = candidate.get("score", candidate.get("similarity"))
    _put_if_present(projected, "score", _bounded_number(score))
    _put_if_present(projected, "rationale", _bounded_text(candidate.get("safe_rationale"), 600))
    return projected


def _sanitize_code_revision(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    git_sha = value.get("git_sha")
    if not isinstance(git_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{7,40}", git_sha):
        return None
    revision: dict[str, Any] = {"git_sha": git_sha.lower()}
    if isinstance(value.get("dirty"), bool):
        revision["dirty"] = value["dirty"]
    base = value.get("base_revision")
    if base is not None and (
        not isinstance(base, str) or not re.fullmatch(r"[0-9a-fA-F]{7,40}", base)
    ):
        revision.pop("base_revision", None)
    return revision


def _sanitize_uuid(value: Any) -> str | None:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        return None


def _sanitize_version(value: Any) -> str | None:
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        return None
    if "://" in value or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]*", value):
        return None
    return value


def _sanitize_evidence_ref(value: Any) -> str | None:
    if not isinstance(value, str) or not 1 <= len(value) <= 200:
        return None
    if (
        ".." in value
        or "://" in value
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", value)
    ):
        return None
    return value


def _sanitize_checks_state(value: Any) -> dict[str, Any]:
    raw = _json_value(value, {})
    if not isinstance(raw, Mapping):
        return {}
    projected: dict[str, Any] = {}
    for check, state in raw.items():
        if check not in _CHECK_KEYS or not isinstance(state, Mapping):
            continue
        safe_state: dict[str, Any] = {}
        status = state.get("status")
        if isinstance(status, str) and status in {
            "pending",
            "running",
            "complete",
            "failed",
            "parked",
        }:
            safe_state["status"] = status
        for key in ("cursor", "total"):
            _put_if_present(safe_state, key, _bounded_int(state.get(key)))
        projected[check] = safe_state
    return projected


def _sanitize_thresholds(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    return {
        key: number
        for key, number in value.items()
        if key in _THRESHOLD_KEYS
        and isinstance(number, (int, float))
        and not isinstance(number, bool)
    }


def _sanitize_configuration(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    projected: dict[str, Any] = {}
    for key in _CONFIG_INT_KEYS:
        minimum, maximum = _CONFIG_INT_BOUNDS[key]
        _put_if_present(projected, key, _bounded_int(value.get(key), minimum, maximum))
    for key in _CONFIG_NUMBER_KEYS:
        minimum, maximum = _CONFIG_NUMBER_BOUNDS[key]
        _put_if_present(
            projected,
            key,
            _bounded_number(value.get(key), minimum, maximum),
        )
    for key in _CONFIG_VERSION_KEYS:
        _put_if_present(projected, key, _sanitize_version(value.get(key)))
    return projected


def _sanitize_versioned_decision(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    decision: dict[str, Any] = {}
    _put_if_present(decision, "audit_event_id", _sanitize_uuid(value.get("audit_event_id")))
    for key in ("provider", "model", "prompt_or_policy_version"):
        _put_if_present(decision, key, _sanitize_version(value.get(key)))
    _put_if_present(decision, "evaluated_at", _sanitize_timestamp(value.get("evaluated_at")))
    return decision


def _sanitize_versioned_trace(finding: Mapping[str, Any]) -> dict[str, Any] | None:
    trace = finding.get("trace") if isinstance(finding.get("trace"), Mapping) else {}
    if str(trace.get("schema_version") or "") != "2":
        return None
    candidates = trace.get("candidates")
    raw_candidates = candidates[:100] if isinstance(candidates, list) else []
    projected_candidates = [
        _sanitize_candidate(candidate)
        for candidate in raw_candidates
        if isinstance(candidate, Mapping)
    ]
    projected_candidates = [candidate for candidate in projected_candidates if candidate]
    review = finding.get("review") if isinstance(finding.get("review"), Mapping) else {}
    return {
        "candidates": projected_candidates,
        "candidate_projection_complete": bool(
            isinstance(candidates, list)
            and len(candidates) <= 100
            and len(projected_candidates) == len(candidates)
        ),
        "considered_candidate_count": _bounded_int(
            trace.get("considered_candidate_count"), 0, 100
        ),
        "decision": _sanitize_versioned_decision(trace.get("decision")),
        "configuration": _sanitize_configuration(trace.get("configuration")),
        "code_revision": _sanitize_code_revision(trace.get("code_revision")),
        "evidence_ref": _sanitize_evidence_ref(trace.get("evidence_ref")),
        "policy_or_rule_version": _sanitize_version(trace.get("policy_or_rule_version")),
        "selection_rationale_code": _sanitize_version(trace.get("selection_rationale_code")),
        "review": _sanitize_reviewer_disposition(review),
    }


def _linked_decision_event(
    trace: Mapping[str, Any] | None,
    audit: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    if trace is None:
        return None
    decision = trace["decision"]
    event_id = decision.get("audit_event_id")
    model = decision.get("model")
    return next(
        (
            event
            for event in audit
            if event.get("event_id") == event_id
            and event.get("action") == "contradiction_adjudication"
            and event.get("model") == model
            and event.get("timestamp") == decision.get("evaluated_at")
        ),
        None,
    )


def _versioned_decision_complete(
    check: str,
    trace: Mapping[str, Any] | None,
    audit: Sequence[Mapping[str, Any]] = (),
) -> bool:
    if trace is None:
        return False
    if check == "C2":
        decision = trace["decision"]
        return bool(
            all(
                decision.get(key)
                for key in (
                    "audit_event_id",
                    "provider",
                    "model",
                    "prompt_or_policy_version",
                    "evaluated_at",
                )
            )
            and _linked_decision_event(trace, audit)
        )
    if check in {"C1", "C4"}:
        return bool(trace["policy_or_rule_version"] and trace["selection_rationale_code"])
    return False


def _configuration_complete(
    check: str,
    configuration: Mapping[str, Any],
    trace: Mapping[str, Any] | None = None,
) -> bool:
    retrieval_snapshot = bool(
        configuration.get("embed_model_id")
        and configuration.get("embed_dim")
        and configuration.get("chunk_max_tokens")
        and "chunk_overlap_tokens" in configuration
        and configuration["chunk_overlap_tokens"] < configuration["chunk_max_tokens"]
    )
    if check == "C1":
        return bool(
            retrieval_snapshot
            and configuration.get("c1_top_k")
            and (
                "c1_similarity_threshold" in configuration
                or "c1_similarity" in configuration
            )
        )
    if check == "C2":
        return bool(
            retrieval_snapshot
            and configuration.get("c2_top_k")
            and (
                "c2_similarity_threshold" in configuration
                or "c2_similarity" in configuration
            )
            and configuration.get("extraction_model_id")
            and configuration.get("adjudication_model_id")
            and trace is not None
            and configuration.get("adjudication_model_id")
            == trace["decision"].get("model")
        )
    return check == "C4"


def _selected_candidate(
    check: str,
    candidates: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    required = {
        "C1": ("episode_id", "segment_id", "rank", "score"),
        "C2": ("episode_id", "segment_id", "claim_id", "rank", "score", "verdict"),
    }.get(check)
    if required is None:
        return None
    return next(
        (
            candidate
            for candidate in candidates
            if candidate.get("selected") is True
            and isinstance(candidate.get("rank"), int)
            and candidate["rank"] >= 1
            and all(key in candidate for key in required)
        ),
        None,
    )


def _candidate_set_complete(check: str, trace: Mapping[str, Any]) -> bool:
    if check == "C4":
        return True
    candidates = trace["candidates"]
    considered_count = trace["considered_candidate_count"]
    if (
        not trace["candidate_projection_complete"]
        or not candidates
        or considered_count != len(candidates)
    ):
        return False
    required = {
        "C1": ("episode_id", "segment_id", "rank", "score"),
        "C2": ("episode_id", "segment_id", "claim_id", "rank", "score", "verdict"),
    }.get(check)
    if required is None:
        return False
    if [candidate.get("rank") for candidate in candidates] != list(
        range(1, considered_count + 1)
    ):
        return False
    if not all(all(key in candidate for key in required) for candidate in candidates):
        return False
    return sum(candidate.get("selected") is True for candidate in candidates) == 1


def _source_evidence_complete(
    check: str,
    finding: Mapping[str, Any],
    citations: Sequence[Mapping[str, Any]],
    trace: Mapping[str, Any],
) -> bool:
    if check == "C4":
        rule_id = _bounded_int(finding.get("rule_id"))
        return bool(
            rule_id is not None
            and any(
                citation.get("rule_id") == rule_id and citation.get("span")
                for citation in citations
            )
        )
    if not _candidate_set_complete(check, trace):
        return False
    candidates = trace["candidates"]
    selected = _selected_candidate(check, candidates)
    if selected is None:
        return False
    if check == "C1":
        return any(
            citation.get("episode_id") == selected.get("episode_id")
            and citation.get("segment_id") == selected.get("segment_id")
            and citation.get("quote")
            for citation in citations
        )
    if check == "C2":
        return any(
            citation.get("episode_id") == selected.get("episode_id")
            and citation.get("segment_id") == selected.get("segment_id")
            and citation.get("claim_id") == selected.get("claim_id")
            and citation.get("prior_claim")
            and selected.get("verdict") == "contradiction"
            for citation in citations
        )
    return False


def _review_complete(review: Mapping[str, Any]) -> bool:
    disposition = review.get("disposition")
    if disposition not in {"open", "accepted", "dismissed", "resolved"}:
        return False
    dated_history = [
        event for event in review.get("history", []) if event.get("occurred_at")
    ]
    if not dated_history:
        return False
    latest = max(dated_history, key=lambda event: _timestamp_epoch(event["occurred_at"]))
    if not (
        latest.get("event_id")
        and latest.get("disposition") == disposition
        and latest.get("actor_role")
        and latest.get("actor_id")
    ):
        return False
    return disposition == "open" or bool(latest.get("safe_context"))


def _json_value(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return default
    return value


def _json_scalar(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def _sanitize_audit_event(event: Mapping[str, Any]) -> dict[str, Any]:
    detail = event.get("detail") if isinstance(event.get("detail"), Mapping) else {}
    safe_detail: dict[str, Any] = {}
    _put_if_present(safe_detail, "prompt_hash", _sanitize_version(detail.get("prompt_hash")))
    for key in (
        "input_tokens",
        "output_tokens",
        "retry_count",
        "cursor",
        "total",
        "findings",
        "units_processed",
        "segments",
    ):
        _put_if_present(safe_detail, key, _bounded_int(detail.get(key)))
    _put_if_present(
        safe_detail,
        "latency_ms",
        _bounded_number(detail.get("latency_ms"), 0.0, 86_400_000.0),
    )
    reasoning = _sanitize_version(detail.get("reasoning_mode"))
    if reasoning is not None and len(reasoning) <= 32:
        safe_detail["reasoning_mode"] = reasoning
    outcome = detail.get("outcome")
    if isinstance(outcome, str) and outcome in {"ok", "error"}:
        safe_detail["outcome"] = outcome
    check = detail.get("check")
    if isinstance(check, str) and check in _CHECK_KEYS:
        safe_detail["check"] = check
    thresholds = _sanitize_thresholds(detail.get("thresholds"))
    if thresholds:
        safe_detail["thresholds"] = thresholds
    checks_state = _sanitize_checks_state(detail.get("checks_state"))
    if checks_state:
        safe_detail["checks_state"] = checks_state
    checks = detail.get("checks")
    if isinstance(checks, list):
        safe_detail["checks"] = [
            check for check in checks[:10] if isinstance(check, str) and check in _CHECK_KEYS
        ]
    return {
        "event_id": _sanitize_uuid(event.get("event_id") or event.get("log_id")) or "",
        "timestamp": _sanitize_timestamp(event.get("timestamp") or event.get("ts")),
        "actor": _bounded_text(event.get("actor"), 80),
        "action": _sanitize_version(event.get("action")),
        "model": _sanitize_version(event.get("model")),
        "detail": safe_detail,
    }


def _sanitize_timestamp(value: Any) -> str | None:
    scalar = _json_scalar(value)
    if not isinstance(scalar, str) or not 1 <= len(scalar) <= 64:
        return None
    if not re.fullmatch(r"[0-9T:+.Z-]+", scalar):
        return None
    try:
        parsed = datetime.fromisoformat(scalar.replace("Z", "+00:00"))
    except ValueError:
        return None
    return scalar if parsed.tzinfo is not None else None


def _timestamp_epoch(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _relevant_audit(check: str, audit: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    if check != "C2":
        return []
    return [event for event in audit if event.get("action") == "contradiction_adjudication"]


def _thresholds_for(check: str, audit: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    prefix = check.lower()
    for event in audit:
        detail = event.get("detail") if isinstance(event.get("detail"), Mapping) else {}
        thresholds = detail.get("thresholds") if isinstance(detail.get("thresholds"), Mapping) else {}
        selected = {key: value for key, value in thresholds.items() if str(key).startswith(prefix)}
        if selected:
            return selected
    return {}


def _clean_revision_complete(revision: Mapping[str, Any] | None) -> bool:
    return bool(
        revision
        and len(str(revision.get("git_sha") or "")) == 40
        and revision.get("dirty") is False
    )


def _finding_trace_status(
    finding: Mapping[str, Any],
    audit: Sequence[Mapping[str, Any]] = (),
) -> str:
    # Legacy JSON findings are partial by construction. A future normalized trace reader must opt
    # into a versioned completeness contract; merely adding truthy fields must never promote a run.
    trace = _sanitize_versioned_trace(finding)
    if trace is None:
        return "partial"

    check = str(finding.get("check") or "")
    citations = [
        _sanitize_citation(citation)
        for citation in (
            finding.get("citations", [])[:100]
            if isinstance(finding.get("citations"), list)
            else []
        )
        if isinstance(citation, Mapping)
    ]
    required = (
        _sanitize_uuid(finding.get("finding_id")),
        _source_evidence_complete(check, finding, citations, trace),
        _versioned_decision_complete(check, trace, audit),
        _configuration_complete(check, trace["configuration"], trace),
        _clean_revision_complete(trace["code_revision"]),
        trace["evidence_ref"],
        _review_complete(trace["review"]),
    )
    return "complete" if all(required) else "partial"


def _trace_status(
    findings: Sequence[Mapping[str, Any]],
    audit: Sequence[Mapping[str, Any]] = (),
) -> str:
    if not findings:
        return "not_applicable"
    statuses = {_finding_trace_status(finding, audit) for finding in findings}
    return "complete" if statuses == {"complete"} else "partial"
