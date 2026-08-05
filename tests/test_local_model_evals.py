from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import scripts.run_local_model_evals as evals


ROOT = Path(__file__).resolve().parents[1]
CHALLENGE = ROOT / "sample-corpus" / "evals" / "contradiction-challenge.json"
COLLECTIVE_HOLDOUT = (
    ROOT / "sample-corpus" / "evals" / "contradiction-collective-holdout.json"
)


def test_golden_suite_covers_verdicts_and_hard_reasoning_categories():
    suite = json.loads(
        (ROOT / "sample-corpus" / "evals" / "contradiction-cases.json").read_text(
            encoding="utf-8"
        )
    )
    verdicts = {case["expected_verdict"] for case in suite["cases"]}
    categories = {case["category"] for case in suite["cases"]}
    assert verdicts == {"contradiction", "consistent", "unrelated"}
    assert categories == {
        "attribution_scope",
        "date_number",
        "lexical_false_positive",
        "negation_quantifier",
        "position_change",
    }
    assert len(suite["cases"]) == 18


def test_adjudication_policy_preserves_named_speaker_attribution():
    assert "Determine claim scope before comparing the propositions" in evals.ADJUDICATION_SYSTEM
    assert 'the verdict MUST be "unrelated"' in evals.ADJUDICATION_SYSTEM
    assert "objective factual assertion" in evals.ADJUDICATION_SYSTEM
    assert "normative policy position" in evals.ADJUDICATION_SYSTEM
    assert 'a single contrary example refutes "always"' in evals.ADJUDICATION_SYSTEM
    assert "do not infer guest status from an unfamiliar name" in evals.ADJUDICATION_SYSTEM
    assert 'the verdict MUST be "contradiction"' in evals.ADJUDICATION_SYSTEM


def test_golden_suite_covers_collective_show_history_across_speakers():
    suite = json.loads(evals.DEFAULT_SUITE.read_text(encoding="utf-8"))["cases"]
    case = next(
        item for item in suite if item["id"] == "collective-show-history-vs-panel-position"
    )
    assert case["draft_speaker"] == "CAL WHITFIELD"
    assert case["prior_speaker"] == "PRIYA RAMAN"
    assert "on this show" in case["draft_claim"]
    assert case["expected_verdict"] == "contradiction"


def test_eval_prompt_uses_the_production_builder_with_speakers():
    prompt = evals._prompt(
        {
            "draft_speaker": "HOST ANIKA",
            "draft_claim": "The date is 2025.",
            "prior_speaker": "GUEST LEILA",
            "prior_claim": "The date is 2024.",
            "episode_id": 2001,
            "episode_title": "Synthetic",
        }
    )

    assert "DRAFT speaker: HOST ANIKA" in prompt
    assert "PRIOR speaker: GUEST LEILA" in prompt


def test_challenge_suite_is_distinct_and_balanced():
    golden = json.loads(evals.DEFAULT_SUITE.read_text(encoding="utf-8"))["cases"]
    challenge = json.loads(CHALLENGE.read_text(encoding="utf-8"))["cases"]

    assert len(challenge) == 12
    assert {case["expected_verdict"] for case in challenge} == {
        "contradiction",
        "consistent",
        "unrelated",
    }
    assert {case["id"] for case in golden}.isdisjoint(case["id"] for case in challenge)
    assert all(case.get("category") for case in challenge)


def test_collective_scope_holdout_is_separate_and_preserves_speaker_roles():
    golden = json.loads(evals.DEFAULT_SUITE.read_text(encoding="utf-8"))["cases"]
    challenge = json.loads(CHALLENGE.read_text(encoding="utf-8"))["cases"]
    holdout = json.loads(COLLECTIVE_HOLDOUT.read_text(encoding="utf-8"))["cases"]

    existing_ids = {case["id"] for case in golden + challenge}
    assert len(holdout) == 5
    assert existing_ids.isdisjoint(case["id"] for case in holdout)
    assert {case["expected_verdict"] for case in holdout} == {
        "contradiction",
        "consistent",
        "unrelated",
    }
    assert all(case.get("draft_speaker") and case.get("prior_speaker") for case in holdout)


def test_claude_runner_disables_tools_and_session_persistence(monkeypatch):
    calls = []
    monkeypatch.setattr(evals.shutil, "which", lambda name: name)

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(
            stdout=json.dumps(
                {
                    "structured_output": {
                        "verdict": "consistent",
                        "confidence": 0.9,
                        "reason": "same fact",
                    },
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                }
            )
        )

    result = evals._run_claude("case", "haiku", run=fake_run)
    command = calls[0][0]
    assert "--safe-mode" in command
    assert "--no-session-persistence" in command
    assert command[command.index("--tools") + 1] == ""
    assert calls[0][1]["input"] == "case"
    assert result["payload"]["verdict"] == "consistent"


def test_codex_runner_is_ephemeral_read_only_and_schema_bound(monkeypatch):
    calls = []
    monkeypatch.setattr(evals.shutil, "which", lambda name: name)

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        output = Path(command[command.index("--output-last-message") + 1])
        output.write_text(
            json.dumps(
                {"verdict": "unrelated", "confidence": 0.8, "reason": "different topics"}
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(stdout='{"usage":{"input_tokens":12,"output_tokens":4}}\n')

    result = evals._run_codex("case", "gpt-test", run=fake_run)
    command = calls[0][0]
    assert "--ephemeral" in command
    assert command[command.index("--sandbox") + 1] == "read-only"
    assert "--output-schema" in command
    assert result["usage"] == {"input_tokens": 12, "output_tokens": 4}


def test_evaluate_scores_exact_verdicts(monkeypatch):
    monkeypatch.setitem(
        evals.RUNNERS,
        "claude",
        lambda prompt, model: {
            "payload": {"verdict": "contradiction", "confidence": 0.9, "reason": "conflict"},
            "usage": {"input_tokens": 10},
        },
    )
    result = evals.evaluate(
        [
            {
                "id": "one",
                "category": "negation_quantifier",
                "draft_claim": "a",
                "prior_claim": "b",
                "episode_id": 1,
                "episode_title": "Synthetic",
                "expected_verdict": "contradiction",
            }
        ],
        "claude",
        "haiku",
    )
    assert result["passed"] == result["total"] == 1
    assert result["finding_gate_passed"] == 1
    assert result["finding_gate_pass_rate"] == 1.0
    assert result["false_positive_count"] == 0
    assert result["false_negative_count"] == 0
    assert result["invalid_response_count"] == 0
    assert result["usage"] == {"input_tokens": 10}
    assert result["by_category"] == {
        "negation_quantifier": {"passed": 1, "total": 1, "pass_rate": 1.0}
    }
    assert result["confusion"] == {"contradiction": {"contradiction": 1}}


def test_finding_gate_treats_consistent_and_unrelated_as_non_findings(monkeypatch):
    monkeypatch.setitem(
        evals.RUNNERS,
        "codex",
        lambda prompt, model: {
            "payload": {"verdict": "consistent", "confidence": 0.9, "reason": "compatible"},
            "usage": {},
        },
    )
    result = evals.evaluate(
        [
            {
                "id": "different-speakers",
                "category": "attribution_scope",
                "draft_claim": "Host A supports the proposal.",
                "prior_claim": "Host B opposes the proposal.",
                "episode_id": 1,
                "episode_title": "Synthetic",
                "expected_verdict": "unrelated",
            }
        ],
        "codex",
        "gpt-test",
    )

    assert result["passed"] == 0
    assert result["finding_gate_passed"] == 1
    assert result["false_positive_count"] == 0
    assert result["false_negative_count"] == 0


def test_invalid_verdict_cannot_score_as_expected_unrelated(monkeypatch):
    monkeypatch.setitem(
        evals.RUNNERS,
        "codex",
        lambda prompt, model: {
            "payload": {"verdict": "NOT_VALID", "confidence": 0.9, "reason": "bad schema"},
            "usage": {},
        },
    )
    result = evals.evaluate(
        [
            {
                "id": "invalid",
                "category": "schema",
                "draft_claim": "A",
                "prior_claim": "B",
                "episode_id": 1,
                "episode_title": "Synthetic",
                "expected_verdict": "unrelated",
            }
        ],
        "codex",
        "gpt-test",
    )

    assert result["passed"] == 0
    assert result["finding_gate_passed"] == 0
    assert result["invalid_response_count"] == 1
    assert result["cases"][0]["actual"] == "invalid"
    assert result["cases"][0]["schema_valid"] is False
