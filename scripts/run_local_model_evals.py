#!/usr/bin/env python3
"""Compare installed local model CLIs on the synthetic C2 golden cases.

The runner uses ephemeral/non-persistent sessions, disables Claude tools, and gives Codex a
read-only empty working directory with instructions not to use tools. It never reads application
credentials or private corpus. Results are development evidence, not deployed AWS proof.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Callable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from editorial_brain.prompts import ADJUDICATION_SYSTEM, build_adjudication_user  # noqa: E402
from editorial_brain.review.contradiction import VALID_VERDICTS

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SUITE = ROOT / "sample-corpus" / "evals" / "contradiction-cases.json"
VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": sorted(VALID_VERDICTS)},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "reason": {"type": "string"},
    },
    "required": ["verdict", "confidence", "reason"],
    "additionalProperties": False,
}


def _prompt(case: dict[str, Any]) -> str:
    return build_adjudication_user(
        draft_speaker=case.get("draft_speaker", "SHOW"),
        draft_claim=case["draft_claim"],
        prior_speaker=case.get("prior_speaker", "SHOW"),
        prior_claim=case["prior_claim"],
        episode_id=case["episode_id"],
        episode_title=case["episode_title"],
    )


def _run_claude(prompt: str, model: str, run: Callable[..., Any] = subprocess.run) -> dict[str, Any]:
    executable = shutil.which("claude")
    if not executable:
        raise RuntimeError("claude CLI is not installed")
    completed = run(
        [
            executable,
            "--print",
            "--model",
            model,
            "--safe-mode",
            "--no-session-persistence",
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(VERDICT_SCHEMA, separators=(",", ":")),
            "--system-prompt",
            ADJUDICATION_SYSTEM,
            # Claude's --tools option is variadic. Keep it last so an empty value
            # cannot consume subsequent CLI options.
            "--tools",
            "",
        ],
        input=prompt,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    envelope = json.loads(completed.stdout)
    payload = envelope.get("structured_output")
    if payload is None:
        payload = json.loads(envelope["result"])
    return {"payload": payload, "usage": envelope.get("usage", {})}


def _codex_usage(stdout: str) -> dict[str, int]:
    usage: dict[str, int] = {}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        candidate = event.get("usage")
        if isinstance(candidate, dict):
            for key, value in candidate.items():
                if isinstance(value, int):
                    usage[key] = usage.get(key, 0) + value
    return usage


def _run_codex(prompt: str, model: str, run: Callable[..., Any] = subprocess.run) -> dict[str, Any]:
    executable = shutil.which("codex")
    if not executable:
        raise RuntimeError("codex CLI is not installed")
    with tempfile.TemporaryDirectory(prefix="editorial-brain-eval-") as temp:
        temp_path = Path(temp)
        schema_path = temp_path / "schema.json"
        output_path = temp_path / "result.json"
        schema_path.write_text(json.dumps(VERDICT_SCHEMA), encoding="utf-8")
        full_prompt = (
            "Do not use tools or inspect files. Return only the schema-conforming decision.\n\n"
            f"SYSTEM POLICY:\n{ADJUDICATION_SYSTEM}\n\nCASE:\n{prompt}"
        )
        completed = run(
            [
                executable,
                "exec",
                "--model",
                model,
                "--ephemeral",
                "--ignore-user-config",
                "--ignore-rules",
                "--skip-git-repo-check",
                "--sandbox",
                "read-only",
                "--output-schema",
                str(schema_path),
                "--output-last-message",
                str(output_path),
                "--json",
                "-",
            ],
            input=full_prompt,
            cwd=temp_path,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        return {
            "payload": json.loads(output_path.read_text(encoding="utf-8")),
            "usage": _codex_usage(completed.stdout),
        }


RUNNERS = {"claude": _run_claude, "codex": _run_codex}


def _strict_eval_verdict(payload: Any) -> tuple[str, float, str, bool]:
    """Validate model adherence without applying the product's fail-closed fallback."""
    if not isinstance(payload, dict):
        return "invalid", 0.0, "response was not an object", False
    verdict = payload.get("verdict")
    confidence = payload.get("confidence")
    reason = payload.get("reason")
    if verdict not in VALID_VERDICTS:
        return "invalid", 0.0, "verdict was outside the allowed schema", False
    if (
        not isinstance(confidence, (int, float))
        or isinstance(confidence, bool)
        or not 0.0 <= float(confidence) <= 1.0
    ):
        return "invalid", 0.0, "confidence was outside the allowed schema", False
    if not isinstance(reason, str):
        return "invalid", 0.0, "reason was outside the allowed schema", False
    return verdict, float(confidence), reason.strip(), True


def evaluate(
    cases: Sequence[dict[str, Any]], provider: str, model: str
) -> dict[str, Any]:
    runner = RUNNERS[provider]
    results = []
    aggregate_usage: dict[str, int] = {}
    for case in cases:
        response = runner(_prompt(case), model)
        verdict, confidence, reason, schema_valid = _strict_eval_verdict(response["payload"])
        for key, value in response.get("usage", {}).items():
            if isinstance(value, int):
                aggregate_usage[key] = aggregate_usage.get(key, 0) + value
        results.append(
            {
                "id": case["id"],
                "category": case.get("category", "uncategorized"),
                "expected": case["expected_verdict"],
                "actual": verdict,
                "passed": schema_valid and verdict == case["expected_verdict"],
                "schema_valid": schema_valid,
                "finding_gate_passed": (
                    schema_valid
                    and (verdict == "contradiction")
                    == (case["expected_verdict"] == "contradiction")
                ),
                "confidence": round(confidence, 3),
                "reason": reason,
            }
        )
    passed = sum(result["passed"] for result in results)
    finding_gate_passed = sum(result["finding_gate_passed"] for result in results)
    invalid_responses = sum(not result["schema_valid"] for result in results)
    false_positives = sum(
        result["actual"] == "contradiction" and result["expected"] != "contradiction"
        for result in results
    )
    false_negatives = sum(
        result["actual"] != "contradiction" and result["expected"] == "contradiction"
        for result in results
    )
    by_category: dict[str, dict[str, Any]] = {}
    confusion: dict[str, dict[str, int]] = {}
    for result in results:
        category = by_category.setdefault(
            result["category"], {"passed": 0, "total": 0, "pass_rate": 0.0}
        )
        category["total"] += 1
        category["passed"] += int(result["passed"])
        expected = confusion.setdefault(result["expected"], {})
        expected[result["actual"]] = expected.get(result["actual"], 0) + 1
    for category in by_category.values():
        category["pass_rate"] = round(category["passed"] / category["total"], 4)
    return {
        "provider": provider,
        "model": model,
        "passed": passed,
        "total": len(results),
        "pass_rate": round(passed / len(results), 4) if results else 0,
        "finding_gate_passed": finding_gate_passed,
        "finding_gate_pass_rate": (
            round(finding_gate_passed / len(results), 4) if results else 0
        ),
        "false_positive_count": false_positives,
        "false_negative_count": false_negatives,
        "invalid_response_count": invalid_responses,
        "usage": aggregate_usage,
        "by_category": by_category,
        "confusion": confusion,
        "cases": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=sorted(RUNNERS), required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--suite", type=Path, default=DEFAULT_SUITE)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    cases = json.loads(args.suite.read_text(encoding="utf-8"))["cases"]
    result = evaluate(cases, args.provider, args.model)
    rendered = json.dumps(result, indent=2)
    print(rendered)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8")
    return 0 if result["passed"] == result["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
