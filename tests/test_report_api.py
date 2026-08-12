"""Read-model API contract and FR9a honesty/redaction tests."""

from __future__ import annotations

import json
from pathlib import Path

import editorial_brain.report_api_handler as handler
from editorial_brain.report_api import CockroachReportSource, FileReportSource, ReportApi
from editorial_brain.report_api_handler import _request_from_event

FIXTURE = Path(__file__).resolve().parents[1] / "sample-corpus" / "demo" / "review-runs.json"
RUN_ID = "11111111-1111-4111-8111-111111111111"
SECOND_RUN_ID = "22222222-2222-4222-8222-222222222222"


def _api() -> ReportApi:
    return ReportApi(FileReportSource(FIXTURE))


def test_run_list_is_a_small_read_projection():
    response = _api().handle("GET", "/api/runs")

    assert response.status == 200
    runs = response.body["data"]["runs"]
    assert [run["run_id"] for run in runs] == [SECOND_RUN_ID, RUN_ID]
    assert runs[0]["summary"]["by_check"] == {"C1": 1, "C2": 1, "C4": 2}
    assert runs[1]["summary"]["by_check"] == {"C1": 1, "C2": 1, "C4": 1}
    assert all("findings" not in run for run in runs)
    assert all("audit" not in run for run in runs)
    assert response.body["data"]["source"]["evidence_status"] == "source_not_live"


def test_run_detail_exposes_available_citations_and_run_audit():
    response = _api().handle("GET", f"/api/runs/{RUN_ID}")

    assert response.status == 200
    run = response.body["data"]["run"]
    assert run["source"]["kind"] == "fixture"
    assert run["source"]["evidence_status"] == "source_not_live"
    assert run["resumed"] is True
    c2 = next(finding for finding in run["findings"] if finding["check"] == "C2")
    assert c2["citations"][0]["episode_id"] == 1006
    assert c2["trace"]["decision"]["status"] == "run_level_only"
    assert c2["trace"]["decision"]["events"][0]["detail"]["prompt_hash"]
    assert c2["trace"]["configuration"]["values"]["c2_top_k"] == 5


def test_missing_fr9a_fields_are_unavailable_not_fabricated():
    run = _api().handle("GET", f"/api/runs/{RUN_ID}").body["data"]["run"]

    for finding in run["findings"]:
        trace = finding["trace"]
        assert finding["finding_id"] is None
        assert trace["status"] == "partial"
        if finding["check"] == "C4":
            assert trace["candidate_set"] == {"status": "not_applicable", "items": []}
            assert trace["decision"]["status"] == "deterministic_rule_only"
        else:
            assert trace["candidate_set"] == {"status": "unavailable", "items": []}
        assert trace["code_revision"] is None
        assert trace["evidence_ref"] is None
        assert trace["reviewer_disposition"] == {"status": "unavailable", "history": []}


def test_citations_are_not_misrepresented_as_ranked_candidates():
    run = _api().handle("GET", f"/api/runs/{RUN_ID}").body["data"]["run"]
    c1 = next(finding for finding in run["findings"] if finding["check"] == "C1")

    assert c1["citations"]
    assert c1["trace"]["candidate_set"]["items"] == []
    assert any("not persisted" in gap for gap in c1["trace"]["limitations"])


def test_audit_projection_drops_prompts_errors_and_unknown_detail_fields(tmp_path):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    detail = payload["runs"][0]["audit"][2]["detail"]
    detail.update(
        {
            "retry_count": 2,
            "reasoning_mode": "standard",
            "prompt": "PRIVATE FULL PROMPT",
            "error": "SENSITIVE-CONNECTION-VALUE",
            "DATABASE_URL": "SENSITIVE-CONNECTION-VALUE",
            "unexpected": "must not pass through",
            "thresholds": {
                "c2_top_k": {"secret": "SENSITIVE-ALLOWED-THRESHOLD"},
                "DATABASE_URL": "SENSITIVE-NESTED-CONNECTION",
            },
            "checks_state": {
                "C2": {
                    "status": {"secret": "SENSITIVE-ALLOWED-STATUS"},
                    "cursor": 5,
                    "private_payload": "SENSITIVE-NESTED-CHECKPOINT",
                },
                "PRIVATE": {"status": "complete"},
            },
        }
    )
    payload["runs"][0]["checks_state"]["C1"]["private_payload"] = (
        "SENSITIVE-RUN-CHECKPOINT"
    )
    fixture = tmp_path / "fixture.json"
    fixture.write_text(json.dumps(payload), encoding="utf-8")

    body = ReportApi(FileReportSource(fixture)).handle("GET", f"/api/runs/{RUN_ID}").body
    encoded = json.dumps(body)

    assert "PRIVATE FULL PROMPT" not in encoded
    assert "SENSITIVE-CONNECTION-VALUE" not in encoded
    assert "SENSITIVE-NESTED-CONNECTION" not in encoded
    assert "SENSITIVE-NESTED-CHECKPOINT" not in encoded
    assert "SENSITIVE-RUN-CHECKPOINT" not in encoded
    assert "SENSITIVE-ALLOWED-THRESHOLD" not in encoded
    assert "SENSITIVE-ALLOWED-STATUS" not in encoded
    assert "unexpected" not in encoded
    assert "prompt_hash" in encoded
    assert detail["retry_count"] == 2
    assert detail["reasoning_mode"] == "standard"


def test_finding_projection_allowlists_nested_trace_fields(tmp_path):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    finding = payload["runs"][0]["findings"][0]
    finding["citations"][0].update(
        {
            "episode_title": {"secret": "PRIVATE-ALLOWED-CITATION"},
            "private_source_text": "PRIVATE-CORPUS-TEXT",
            "connection": "PRIVATE-CONNECTION",
        }
    )
    finding["trace"] = {
        "candidates": [
            {
                "rank": 1,
                "episode_id": 1004,
                "selected": True,
                "score": 0.82,
                "citation_excerpt": "Synthetic safe excerpt.",
                "safe_rationale": "Same synthetic topic.",
                "speaker": {"secret": "PRIVATE-ALLOWED-CANDIDATE"},
                "rationale": "PRIVATE-INTERNAL-RATIONALE",
                "private_source_text": "PRIVATE-CANDIDATE-TEXT",
            }
        ],
        "code_revision": {
            "git_sha": "0123456789abcdef",
            "dirty": False,
            "private_build_path": "PRIVATE-BUILD-PATH",
        },
        "evidence_ref": "LOCAL-SYNTHETIC-01",
    }
    finding["review"] = {
        "status": "dismissed",
        "safe_context": "Intentional synthetic callback.",
        "private_actor": "PRIVATE-ACTOR",
        "context": "PRIVATE-REVIEW-CONTEXT",
        "history": [
            {
                "event_id": "event-1",
                "disposition": "dismissed",
                "safe_context": "Intentional synthetic callback.",
                "actor": "PRIVATE-ACTOR",
                "context": "PRIVATE-REVIEW-CONTEXT",
            },
            {
                "event_id": "event-2",
                "disposition": "open",
                "safe_context": {"secret": "PRIVATE-ALLOWED-REVIEW-CONTEXT"},
            },
        ],
    }
    fixture = tmp_path / "fixture.json"
    fixture.write_text(json.dumps(payload), encoding="utf-8")

    body = ReportApi(FileReportSource(fixture)).handle("GET", f"/api/runs/{RUN_ID}").body
    encoded = json.dumps(body)
    projected = next(
        item
        for item in body["data"]["run"]["findings"]
        if item["check"] == finding["check"]
    )

    assert projected["trace"]["candidate_set"]["items"][0] == {
        "rank": 1,
        "episode_id": 1004,
        "selected": True,
        "citation_excerpt": "Synthetic safe excerpt.",
        "score": 0.82,
        "rationale": "Same synthetic topic.",
    }
    assert projected["trace"]["reviewer_disposition"]["safe_context"] == (
        "Intentional synthetic callback."
    )
    assert "PRIVATE-CORPUS-TEXT" not in encoded
    assert "PRIVATE-CONNECTION" not in encoded
    assert "PRIVATE-CANDIDATE-TEXT" not in encoded
    assert "PRIVATE-INTERNAL-RATIONALE" not in encoded
    assert "PRIVATE-ACTOR" not in encoded
    assert "PRIVATE-REVIEW-CONTEXT" not in encoded
    assert "PRIVATE-BUILD-PATH" not in encoded
    assert "PRIVATE-ALLOWED-CITATION" not in encoded
    assert "PRIVATE-ALLOWED-CANDIDATE" not in encoded
    assert "PRIVATE-ALLOWED-REVIEW-CONTEXT" not in encoded
    assert projected["trace"]["code_revision"] == {
        "git_sha": "0123456789abcdef",
        "dirty": False,
    }


def test_legacy_truthy_trace_fields_cannot_claim_complete(tmp_path):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    finding = payload["runs"][0]["findings"][0]
    finding["finding_id"] = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    finding["trace"] = {
        "candidates": [{"rank": 1, "selected": True, "score": 0.9}],
        "policy_or_rule_version": "rule-v1",
        "selection_rationale_code": "threshold_match",
        "configuration": {"top_k": 5},
        "code_revision": {"git_sha": "0123456789abcdef", "dirty": False},
        "evidence_ref": "LOCAL-SYNTHETIC-01",
    }
    finding["review"] = {
        "disposition": "resolved",
        "history": [{"event_id": "event-1", "disposition": "resolved"}],
    }
    fixture = tmp_path / "legacy-trace.json"
    fixture.write_text(json.dumps(payload), encoding="utf-8")

    run = ReportApi(FileReportSource(fixture)).handle("GET", f"/api/runs/{RUN_ID}").body[
        "data"
    ]["run"]
    projected = next(item for item in run["findings"] if item["check"] == finding["check"])

    assert projected["trace"]["status"] == "partial"
    assert run["trace_status"] == "partial"


def test_versioned_trace_requires_direct_decision_and_safe_lifecycle(tmp_path):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    finding = next(item for item in payload["runs"][0]["findings"] if item["check"] == "C2")
    payload["runs"][0]["findings"] = [finding]
    finding["finding_id"] = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    finding["trace"] = {
        "schema_version": 2,
        "considered_candidate_count": 1,
        "candidates": [
            {
                "rank": 1,
                "episode_id": 1006,
                "segment_id": "10060000-0000-4000-8000-000000000006",
                "claim_id": "10060000-0000-4000-8000-000000000106",
                "selected": True,
                "score": 0.91,
                "verdict": "contradiction",
            }
        ],
        "decision": {
            "audit_event_id": "20000000-0000-4000-8000-000000000003",
            "provider": "aws-bedrock",
            "model": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
            "prompt_or_policy_version": "sha256:abc123",
            "evaluated_at": "2026-07-30T10:45:08-07:00",
        },
        "configuration": {
            "c2_top_k": 5,
            "c2_similarity_threshold": 0.36,
            "embed_model_id": "amazon.titan-embed-text-v2:0",
            "embed_dim": 1024,
            "chunk_max_tokens": 512,
            "chunk_overlap_tokens": 64,
            "extraction_model_id": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
            "adjudication_model_id": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
        },
        "code_revision": {
            "git_sha": "0123456789abcdef0123456789abcdef01234567",
            "dirty": False,
        },
        "evidence_ref": "LOCAL-SYNTHETIC-01",
    }
    finding["review"] = {
        "disposition": "accepted",
        "history": [
            {
                "event_id": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
                "disposition": "accepted",
                "occurred_at": "2026-08-02T23:02:00-07:00",
                "actor_role": "editor_owner",
                "actor_id": "reviewer-demo-1",
                "safe_context": "Synthetic correction queued.",
            }
        ],
    }
    fixture = tmp_path / "v2-trace.json"
    fixture.write_text(json.dumps(payload), encoding="utf-8")

    api = ReportApi(FileReportSource(fixture))
    assert api.handle("GET", "/api/runs").body["data"]["runs"][0][
        "trace_status"
    ] == "detail_required"
    run = api.handle("GET", f"/api/runs/{RUN_ID}").body["data"]["run"]

    trace = run["findings"][0]["trace"]
    assert trace["status"] == "complete"
    assert trace["decision"]["kind"] == "model_adjudication"
    assert trace["decision"]["status"] == "direct"
    assert trace["decision"]["audit_event_id"] == "20000000-0000-4000-8000-000000000003"
    assert trace["decision"]["provider"] == "aws-bedrock"
    assert trace["decision"]["model"] == "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    assert trace["decision"]["prompt_or_policy_version"] == "sha256:abc123"
    assert trace["decision"]["evaluated_at"] == "2026-07-30T10:45:08-07:00"
    assert trace["configuration"] == {
        "status": "finding_level",
        "values": {
            "c2_top_k": 5,
            "c2_similarity_threshold": 0.36,
            "embed_model_id": "amazon.titan-embed-text-v2:0",
            "embed_dim": 1024,
            "chunk_max_tokens": 512,
            "chunk_overlap_tokens": 64,
            "extraction_model_id": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
            "adjudication_model_id": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
        },
    }
    assert trace["code_revision"] == {
        "git_sha": "0123456789abcdef0123456789abcdef01234567",
        "dirty": False,
    }
    assert trace["reviewer_disposition"]["history"][0]["occurred_at"] == (
        "2026-08-02T23:02:00-07:00"
    )
    assert trace["reviewer_disposition"]["history"][0]["actor_role"] == "editor_owner"
    assert trace["reviewer_disposition"]["history"][0]["actor_id"] == "reviewer-demo-1"
    assert run["trace_status"] == "complete"

    finding["trace"]["code_revision"].pop("dirty")
    fixture.write_text(json.dumps(payload), encoding="utf-8")
    unknown_revision_state = ReportApi(FileReportSource(fixture)).handle(
        "GET", f"/api/runs/{RUN_ID}"
    ).body["data"]["run"]["findings"][0]["trace"]
    assert unknown_revision_state["status"] == "partial"
    finding["trace"]["code_revision"]["dirty"] = False

    finding["trace"]["candidates"].append({"unsafe": "PRIVATE-CANDIDATE"})
    fixture.write_text(json.dumps(payload), encoding="utf-8")
    malformed_set = ReportApi(FileReportSource(fixture)).handle(
        "GET", f"/api/runs/{RUN_ID}"
    ).body["data"]["run"]["findings"][0]["trace"]
    assert malformed_set["status"] == "partial"
    assert "PRIVATE-CANDIDATE" not in json.dumps(malformed_set)
    finding["trace"]["candidates"] = finding["trace"]["candidates"][:1]

    finding["trace"]["considered_candidate_count"] = 2
    finding["trace"]["candidates"].append(
        {
            "rank": 3,
            "episode_id": 1006,
            "segment_id": "10060000-0000-4000-8000-000000000006",
            "claim_id": "10060000-0000-4000-8000-000000000106",
            "selected": False,
            "score": 0.4,
            "verdict": "consistent",
        }
    )
    fixture.write_text(json.dumps(payload), encoding="utf-8")
    unordered = ReportApi(FileReportSource(fixture)).handle(
        "GET", f"/api/runs/{RUN_ID}"
    ).body["data"]["run"]["findings"][0]["trace"]
    assert unordered["status"] == "partial"
    assert any("source locator" in gap for gap in unordered["limitations"])

    finding["trace"]["considered_candidate_count"] = 1
    finding["trace"]["candidates"] = finding["trace"]["candidates"][:1]
    finding["trace"]["decision"]["audit_event_id"] = (
        "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    )
    fixture.write_text(json.dumps(payload), encoding="utf-8")
    unlinked = ReportApi(FileReportSource(fixture)).handle(
        "GET", f"/api/runs/{RUN_ID}"
    ).body["data"]["run"]["findings"][0]["trace"]
    assert unlinked["status"] == "partial"
    assert unlinked["decision"]["status"] == "run_level_only"
    assert any("audit linkage" in gap for gap in unlinked["limitations"])


def test_versioned_style_trace_exposes_rule_rationale_and_exact_span(tmp_path):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    finding = next(item for item in payload["runs"][0]["findings"] if item["check"] == "C4")
    payload["runs"][0]["findings"] = [finding]
    finding["finding_id"] = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    finding["trace"] = {
        "schema_version": 2,
        "policy_or_rule_version": "style-policy-v1",
        "selection_rationale_code": "exact-span-match",
        "configuration": {},
        "code_revision": {
            "git_sha": "0123456789abcdef0123456789abcdef01234567",
            "dirty": False,
        },
        "evidence_ref": "LOCAL-SYNTHETIC-STYLE-01",
    }
    finding["review"] = {
        "disposition": "accepted",
        "history": [
            {
                "event_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                "disposition": "accepted",
                "occurred_at": "2026-08-02T23:01:00-07:00",
                "actor_role": "editor_owner",
                "actor_id": "reviewer-demo-1",
                "safe_context": "Synthetic edit considered.",
            },
            {
                "event_id": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
                "disposition": "dismissed",
                "occurred_at": "2026-08-02T23:02:00-07:00",
                "actor_role": "editor_owner",
                "actor_id": "reviewer-demo-2",
                "safe_context": "Intentional synthetic style example.",
            }
        ],
    }
    fixture = tmp_path / "v2-style-trace.json"
    fixture.write_text(json.dumps(payload), encoding="utf-8")

    trace = ReportApi(FileReportSource(fixture)).handle(
        "GET", f"/api/runs/{RUN_ID}"
    ).body["data"]["run"]["findings"][0]["trace"]

    assert trace["status"] == "complete"
    assert trace["decision"]["status"] == "direct"
    assert trace["decision"]["policy_or_rule_version"] == "style-policy-v1"
    assert trace["decision"]["selection_rationale_code"] == "exact-span-match"
    assert trace["candidate_set"] == {"status": "not_applicable", "items": []}
    assert trace["reviewer_disposition"]["disposition"] == "dismissed"
    assert trace["reviewer_disposition"]["safe_context"] == (
        "Intentional synthetic style example."
    )


def test_versioned_continuity_trace_requires_reproducible_retrieval_snapshot(tmp_path):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    finding = next(item for item in payload["runs"][0]["findings"] if item["check"] == "C1")
    payload["runs"][0]["findings"] = [finding]
    finding["finding_id"] = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    finding["trace"] = {
        "schema_version": 2,
        "considered_candidate_count": 1,
        "candidates": [
            {
                "rank": 1,
                "episode_id": 1004,
                "segment_id": "10040000-0000-4000-8000-000000000004",
                "selected": True,
                "score": 0.89,
            }
        ],
        "policy_or_rule_version": "continuity-policy-v1",
        "selection_rationale_code": "above-threshold",
        "configuration": {
            "c1_top_k": 5,
            "c1_similarity_threshold": 0.6,
            "embed_model_id": "amazon.titan-embed-text-v2:0",
            "embed_dim": 1024,
            "chunk_max_tokens": 512,
            "chunk_overlap_tokens": 64,
        },
        "code_revision": {
            "git_sha": "0123456789abcdef0123456789abcdef01234567",
            "dirty": False,
        },
        "evidence_ref": "LOCAL-SYNTHETIC-CONTINUITY-01",
    }
    finding["review"] = {
        "disposition": "open",
        "history": [
            {
                "event_id": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
                "disposition": "open",
                "occurred_at": "2026-08-02T23:02:00-07:00",
                "actor_role": "editor_owner",
                "actor_id": "reviewer-demo-1",
            }
        ],
    }
    fixture = tmp_path / "v2-continuity-trace.json"
    fixture.write_text(json.dumps(payload), encoding="utf-8")

    trace = ReportApi(FileReportSource(fixture)).handle(
        "GET", f"/api/runs/{RUN_ID}"
    ).body["data"]["run"]["findings"][0]["trace"]

    assert trace["status"] == "complete"
    assert trace["candidate_set"]["considered_count"] == 1
    assert trace["decision"]["policy_or_rule_version"] == "continuity-policy-v1"
    assert trace["decision"]["selection_rationale_code"] == "above-threshold"

    finding["trace"]["configuration"].pop("embed_dim")
    fixture.write_text(json.dumps(payload), encoding="utf-8")
    incomplete = ReportApi(FileReportSource(fixture)).handle(
        "GET", f"/api/runs/{RUN_ID}"
    ).body["data"]["run"]["findings"][0]["trace"]
    assert incomplete["status"] == "partial"
    assert any("configuration" in gap for gap in incomplete["limitations"])


def test_malformed_versioned_trace_is_partial_and_never_leaks_nested_values(tmp_path):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    finding = next(item for item in payload["runs"][0]["findings"] if item["check"] == "C2")
    payload["runs"][0]["findings"] = [finding]
    finding.update(
        {
            "finding_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            "check": {"secret": "PRIVATE-TOP-LEVEL-CHECK"},
            "severity": {"secret": "PRIVATE-TOP-LEVEL-SEVERITY"},
            "draft_excerpt": {"secret": "PRIVATE-TOP-LEVEL-EXCERPT"},
            "message": {"secret": "PRIVATE-TOP-LEVEL-MESSAGE"},
            "draft_seq": {"secret": "PRIVATE-TOP-LEVEL-SEQUENCE"},
            "rule_id": {"secret": "PRIVATE-TOP-LEVEL-RULE"},
        }
    )
    finding["trace"] = {
        "schema_version": 2,
        "candidates": [{"rank": 1, "selected": True}],
        "decision": {
            "audit_event_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            "provider": "aws-bedrock",
            "model": "model-v1",
            "prompt_or_policy_version": "prompt-v1",
            "evaluated_at": {"secret": "PRIVATE-DECISION-TIME"},
        },
        "configuration": {
            "c2_top_k": {"secret": "PRIVATE-CONFIG-VALUE"},
            "unknown": "PRIVATE-CONFIG-UNKNOWN",
        },
        "code_revision": {"git_sha": "0123456", "dirty": True},
        "evidence_ref": "LOCAL-SYNTHETIC-01",
    }
    finding["review"] = {
        "disposition": "accepted",
        "history": [
            {
                "event_id": {"secret": "PRIVATE-REVIEW-EVENT"},
                "disposition": "accepted",
                "occurred_at": {"secret": "PRIVATE-REVIEW-TIME"},
            }
        ],
    }
    fixture = tmp_path / "malformed-v2-trace.json"
    fixture.write_text(json.dumps(payload), encoding="utf-8")

    run = ReportApi(FileReportSource(fixture)).handle("GET", f"/api/runs/{RUN_ID}").body["data"]["run"]
    projected = run["findings"][0]
    encoded = json.dumps(run)

    assert projected["trace"]["status"] == "partial"
    assert projected["trace"]["decision"]["status"] == "unavailable"
    assert projected["trace"]["configuration"] == {"status": "unavailable", "values": {}}
    assert projected["check"] == "unknown"
    assert projected["severity"] == "info"
    assert projected["draft_excerpt"] == ""
    assert projected["message"] == ""
    assert projected["draft_seq"] is None
    assert projected["rule_id"] is None
    for secret in (
        "PRIVATE-TOP-LEVEL-CHECK",
        "PRIVATE-TOP-LEVEL-SEVERITY",
        "PRIVATE-TOP-LEVEL-EXCERPT",
        "PRIVATE-TOP-LEVEL-MESSAGE",
        "PRIVATE-TOP-LEVEL-SEQUENCE",
        "PRIVATE-TOP-LEVEL-RULE",
        "PRIVATE-DECISION-TIME",
        "PRIVATE-CONFIG-VALUE",
        "PRIVATE-CONFIG-UNKNOWN",
        "PRIVATE-REVIEW-EVENT",
        "PRIVATE-REVIEW-TIME",
    ):
        assert secret not in encoded


def test_api_rejects_writes_and_bad_ids():
    write = _api().handle("POST", "/api/runs")
    invalid = _api().handle("GET", "/api/runs/not-a-uuid")
    missing = _api().handle("GET", "/api/runs/33333333-3333-4333-8333-333333333333")

    assert write.status == 405
    assert write.body["error"]["code"] == "method_not_allowed"
    assert write.headers["Allow"] == "GET, OPTIONS"
    assert invalid.status == 400
    assert invalid.body["error"]["code"] == "invalid_run_id"
    assert missing.status == 404


def test_function_url_event_adapter_supports_payload_v2():
    method, target = _request_from_event(
        {
            "rawPath": f"/api/runs/{RUN_ID}",
            "rawQueryString": "view=detail",
            "requestContext": {"http": {"method": "GET"}},
        }
    )

    assert method == "GET"
    assert target == f"/api/runs/{RUN_ID}?view=detail"


def test_function_url_adapter_returns_json_and_exact_origin_cors(monkeypatch):
    class Connection:
        def close(self):
            self.closed = True

    connection = Connection()
    monkeypatch.setattr(handler.Config, "from_env", lambda: object())
    monkeypatch.setattr(handler, "_database_url", lambda config: "redacted-dsn")
    monkeypatch.setattr(handler, "connect", lambda dsn: connection)
    monkeypatch.setattr(
        handler,
        "CockroachReportSource",
        lambda conn, allowed_run_ids: FileReportSource(FIXTURE),
    )
    monkeypatch.setenv("REPORT_UI_ORIGIN", "https://demo.example")
    monkeypatch.setenv("REPORT_PUBLIC_RUN_IDS", RUN_ID)

    response = handler.lambda_handler(
        {
            "rawPath": "/api/runs",
            "requestContext": {"http": {"method": "GET"}},
            "headers": {"Origin": "https://demo.example"},
        }
    )

    assert response["statusCode"] == 200
    assert response["headers"]["Access-Control-Allow-Origin"] == "https://demo.example"
    assert json.loads(response["body"])["data"]["runs"]
    assert connection.closed is True


def test_function_url_preflight_never_opens_a_database_connection(monkeypatch):
    monkeypatch.setenv("REPORT_UI_ORIGIN", "https://demo.example")
    monkeypatch.setattr(
        handler,
        "connect",
        lambda dsn: (_ for _ in ()).throw(AssertionError("preflight opened a database connection")),
    )

    response = handler.lambda_handler(
        {
            "rawPath": "/api/runs",
            "requestContext": {"http": {"method": "OPTIONS"}},
            "headers": {"origin": "https://demo.example"},
        }
    )

    assert response["statusCode"] == 204
    assert response["body"] == ""
    assert response["headers"]["Access-Control-Allow-Methods"] == "GET, OPTIONS"


def test_function_url_empty_allowlist_exposes_nothing_without_database_or_secret(monkeypatch):
    monkeypatch.delenv("REPORT_PUBLIC_RUN_IDS", raising=False)
    monkeypatch.delenv("REPORT_PRODUCER_JOBS_TABLE", raising=False)
    monkeypatch.setattr(
        handler.Config,
        "from_env",
        lambda: (_ for _ in ()).throw(AssertionError("empty allowlist resolved configuration")),
    )
    monkeypatch.setattr(
        handler,
        "connect",
        lambda dsn: (_ for _ in ()).throw(AssertionError("empty allowlist opened a database")),
    )

    response = handler.lambda_handler(
        {"rawPath": "/api/runs", "requestContext": {"http": {"method": "GET"}}}
    )

    assert response["statusCode"] == 200
    assert json.loads(response["body"])["data"]["runs"] == []


def test_trusted_completed_producer_job_is_added_before_frozen_fallback(monkeypatch):
    promoted = "22222222-2222-4222-8222-222222222222"

    class Table:
        def get_item(self, **kwargs):
            assert kwargs["ConsistentRead"] is True
            assert kwargs["Key"]["scenario_key"].endswith("#2026-08-08.1")
            return {"Item": {"state": "complete", "result_run_id": promoted}}

    class Dynamo:
        def Table(self, name):
            assert name == "producer-jobs"
            return Table()

    class Boto:
        @staticmethod
        def resource(name):
            assert name == "dynamodb"
            return Dynamo()

    monkeypatch.setitem(__import__("sys").modules, "boto3", Boto)
    monkeypatch.setenv("REPORT_PRODUCER_JOBS_TABLE", "producer-jobs")
    monkeypatch.setenv("REPORT_PUBLIC_RUN_IDS", RUN_ID)

    assert handler._public_run_ids() == [promoted, RUN_ID]


def test_unfinished_or_invalid_producer_job_keeps_frozen_fallback(monkeypatch):
    class Table:
        item = {"state": "running", "result_run_id": "not-a-uuid"}

        def get_item(self, **kwargs):
            return {"Item": self.item}

    class Dynamo:
        def Table(self, name):
            return Table()

    class Boto:
        @staticmethod
        def resource(name):
            return Dynamo()

    monkeypatch.setitem(__import__("sys").modules, "boto3", Boto)
    monkeypatch.setenv("REPORT_PRODUCER_JOBS_TABLE", "producer-jobs")
    monkeypatch.setenv("REPORT_PUBLIC_RUN_IDS", RUN_ID)

    assert handler._public_run_ids() == [RUN_ID]
    Table.item = {"state": "complete", "result_run_id": "not-a-uuid"}
    assert handler._public_run_ids() == [RUN_ID]


def test_completed_campaign_jobs_are_sorted_and_added_before_frozen_fallback(monkeypatch):
    older = "22222222-2222-4222-8222-222222222222"
    newer = "33333333-3333-4333-8333-333333333333"

    class Table:
        def get_item(self, **kwargs):
            return {}

        def scan(self, **kwargs):
            assert "Limit" not in kwargs
            assert kwargs["ExpressionAttributeValues"] == {
                ":job": "job",
                ":complete": "complete",
            }
            return {
                "Items": [
                    {
                        "scenario_key": "JOB#44444444-4444-4444-8444-444444444444",
                        "job_id": "44444444-4444-4444-8444-444444444444",
                        "scenario_id": "planted-review-1012",
                        "scenario_version": "2026-08-12.1",
                        "record_type": "job",
                        "state": "complete",
                        "updated_at": "2026-08-12T09:00:00Z",
                        "result_run_id": older,
                    },
                    {
                        "scenario_key": "JOB#55555555-5555-4555-8555-555555555555",
                        "job_id": "55555555-5555-4555-8555-555555555555",
                        "scenario_id": "planted-review-1013",
                        "scenario_version": "2026-08-12.1",
                        "record_type": "job",
                        "state": "complete",
                        "updated_at": "2026-08-12T10:00:00Z",
                        "result_run_id": newer,
                    },
                ]
            }

    class Dynamo:
        def Table(self, name):
            assert name == "producer-jobs"
            return Table()

    class Boto:
        @staticmethod
        def resource(name):
            assert name == "dynamodb"
            return Dynamo()

    monkeypatch.setitem(__import__("sys").modules, "boto3", Boto)
    monkeypatch.setenv("REPORT_PRODUCER_JOBS_TABLE", "producer-jobs")
    monkeypatch.setenv("REPORT_PUBLIC_RUN_IDS", RUN_ID)

    assert handler._public_run_ids() == [newer, older, RUN_ID]


def test_completed_non_campaign_job_is_never_promoted_to_the_anonymous_report(monkeypatch):
    untrusted = "66666666-6666-4666-8666-666666666666"

    class Table:
        def get_item(self, **kwargs):
            return {}

        def scan(self, **kwargs):
            return {
                "Items": [
                    {
                        "scenario_key": "JOB#77777777-7777-4777-8777-777777777777",
                        "job_id": "77777777-7777-4777-8777-777777777777",
                        "scenario_id": "private-editorial-review",
                        "scenario_version": "2026-08-12.1",
                        "record_type": "job",
                        "state": "complete",
                        "updated_at": "2026-08-12T11:00:00Z",
                        "result_run_id": untrusted,
                    }
                ]
            }

    class Dynamo:
        def Table(self, name):
            return Table()

    class Boto:
        @staticmethod
        def resource(name):
            return Dynamo()

    monkeypatch.setitem(__import__("sys").modules, "boto3", Boto)
    monkeypatch.setenv("REPORT_PRODUCER_JOBS_TABLE", "producer-jobs")
    monkeypatch.setenv("REPORT_PUBLIC_RUN_IDS", RUN_ID)

    assert handler._public_run_ids() == [RUN_ID]


def test_cockroach_source_is_select_only_and_normalizes_json_rows():
    run_row = (
        RUN_ID,
        "1010-draft",
        "2026-07-30T10:42:11-07:00",
        "2026-07-30T10:46:19-07:00",
        "complete",
        '{"C1":{"status":"complete","cursor":12}}',
        '[{"check":"C1","severity":"error","citations":[]}]',
    )
    audit_row = (
        "20000000-0000-4000-8000-000000000001",
        "2026-07-30T10:42:11-07:00",
        "review-agent",
        "run_started",
        None,
        '{"thresholds":{"c1_similarity":0.82}}',
    )

    class Cursor:
        def __init__(self, rows):
            self.rows = rows
            self.sql = ""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def execute(self, sql, params):
            self.sql = sql
            connection.statements.append((" ".join(sql.split()), params))

        def fetchall(self):
            return self.rows

        def fetchone(self):
            return self.rows[0] if self.rows else None

    class Connection:
        def __init__(self):
            self.statements = []
            self.cursor_results = [[run_row], [run_row], [audit_row]]

        def cursor(self):
            return Cursor(self.cursor_results.pop(0))

    connection = Connection()
    source = CockroachReportSource(connection, allowed_run_ids=[RUN_ID])

    listed = source.list_runs()
    fetched = source.get_run(RUN_ID)
    audit = source.list_audit_events(RUN_ID)

    assert listed[0]["findings"][0]["check"] == "C1"
    assert fetched["checks_state"]["C1"]["cursor"] == 12
    assert audit[0]["detail"]["thresholds"]["c1_similarity"] == 0.82
    assert all(statement.lstrip().upper().startswith("SELECT") for statement, _ in connection.statements)
    assert list(connection.statements[0][1][0]) == [RUN_ID]


def test_cockroach_source_fails_closed_without_public_run_allowlist():
    class Connection:
        def cursor(self):  # pragma: no cover - must never be reached
            raise AssertionError("empty public allowlist queried the database")

    source = CockroachReportSource(Connection(), allowed_run_ids=[])

    assert source.list_runs() == []
    assert source.get_run(RUN_ID) is None
    assert source.list_audit_events(RUN_ID) == []
