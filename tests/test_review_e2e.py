"""End-to-end review of the planted draft (S1-11).

Ingests the nine sample episodes, then reviews `1010-draft.md` against them and checks the findings
against `sample-corpus/PLANTED-ERRORS.md` — including the expected non-findings.

**What the doubles do and do not prove.** `BagOfWordsEmbedder` scores by word overlap, not meaning,
and the adjudicator here is a deterministic rule rather than a language model. So this file does not
show that the production thresholds are right or that Claude judges contradictions well — ADR-002
and ADR-004 own those questions and need a real cluster. What it does show is that the *machinery*
is correct end to end: retrieval ranks the true source first, candidates above the cutoff reach the
adjudicator, verdicts become correctly-cited findings, and the report renders. Those are claims
about this code, and they are exactly the claims that break silently when someone edits it.

Thresholds below are set for the bag-of-words double and are deliberately not the production
defaults; the probe values they come from are in the comments.
"""

from __future__ import annotations

import json
import re

import pytest
from conftest import (
    BagOfWordsEmbedder,
    SemanticRepository,
    SentenceClaimExtractor,
    FakeLLM,
    load_seed_style_rules,
)
from editorial_brain.config import Config
from editorial_brain.ingest import ingest_script_text
from editorial_brain.review.contradiction import ContradictionCheck
from editorial_brain.review.continuity import ContinuityCheck
from editorial_brain.review.report import build_report, render_markdown
from editorial_brain.review.runner import ReviewRunner
from editorial_brain.review.style import StyleCheck

# Measured against the corpus with BagOfWordsEmbedder:
#   C1 — the Rotterdam retell scores 0.66; every other draft segment is below 0.39.
#   C2 — the AI Act date pair scores 0.40, the audit pair 0.31.
E2E_C1_THRESHOLD = 0.55
E2E_C2_THRESHOLD = 0.28

_SIGNIFICANT = re.compile(r"[a-z0-9']{4,}")
_STOP = frozenset({"that", "this", "with", "from", "have", "they", "then", "than", "what", "when",
                   "were", "been", "will", "would", "about", "there", "their", "which", "because",
                   "just", "more", "most", "some", "said", "show", "into", "over", "only", "also"})
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")


def _significant(text: str) -> set[str]:
    return {w for w in _SIGNIFICANT.findall(text.lower()) if w not in _STOP}


def _adjudicator(prompt: str, action: str) -> str:
    """Stand-in for the adjudication model.

    Deliberately mechanical: same topic AND (conflicting years OR opposed audit stances) is a
    contradiction; same topic otherwise is consistent; different topics are unrelated. It is not
    pretending to be Claude — it exists so the pipeline around the model can be tested.
    """
    if action == "collective_history_adjudication":
        draft = re.search(
            r'DRAFT collective-history claim.*?"""(.*?)"""', prompt, re.S
        ).group(1).strip()
        contradictions = []
        for candidate, prior in re.findall(
            r'(\d+)\. PRIOR speaker:.*?Claim: """(.*?)"""', prompt, re.S
        ):
            d, p = draft.lower(), prior.lower()
            if ("voluntary" in d and "mandatory" in p) or (
                "mandatory" in d and "voluntary" in p
            ):
                contradictions.append(
                    {
                        "candidate": int(candidate),
                        "confidence": 0.9,
                        "reason": "Opposed positions on whether audits are mandatory.",
                    }
                )
        return json.dumps({"contradictions": contradictions})

    draft = re.search(r'DRAFT claim.*?"""(.*?)"""', prompt, re.S).group(1).strip()
    prior = re.search(r'PRIOR claim.*?"""(.*?)"""', prompt, re.S).group(1).strip()

    if len(_significant(draft) & _significant(prior)) < 2:
        return json.dumps({"verdict": "unrelated", "confidence": 0.9, "reason": "Different subjects."})

    draft_years, prior_years = set(_YEAR.findall(draft)), set(_YEAR.findall(prior))
    if draft_years and prior_years and draft_years != prior_years:
        return json.dumps({"verdict": "contradiction", "confidence": 0.95,
                           "reason": f"Draft says {sorted(draft_years)}, archive says {sorted(prior_years)}."})

    d, p = draft.lower(), prior.lower()
    if ("voluntary" in d and "mandatory" in p) or ("mandatory" in d and "voluntary" in p):
        return json.dumps({"verdict": "contradiction", "confidence": 0.9,
                           "reason": "Opposed positions on whether audits are mandatory."})

    return json.dumps({"verdict": "consistent", "confidence": 0.8, "reason": "Compatible."})


@pytest.fixture(scope="module")
def reviewed(request):
    """Ingest the corpus once, review the draft, return (result, repo)."""
    episodes = sorted((request.config.rootpath / "sample-corpus" / "episodes").glob("*.md"))
    draft_path = request.config.rootpath / "sample-corpus" / "drafts" / "1010-draft.md"

    embedder = BagOfWordsEmbedder()
    repo = SemanticRepository(load_seed_style_rules())
    config = Config(
        embed_dim=embedder.dim,
        chunk_max_tokens=512,
        chunk_overlap_tokens=64,
        c1_similarity_threshold=E2E_C1_THRESHOLD,
        c2_similarity_threshold=E2E_C2_THRESHOLD,
        c1_min_tokens=25,
        c1_top_k=5,
        c2_top_k=5,
    )
    extractor = SentenceClaimExtractor()

    for path in episodes:
        ingest_script_text(
            path.read_text(encoding="utf-8"), script_key=f"scripts/SAMPLE/{path.name}",
            embedder=embedder, repo=repo, config=config, claim_extractor=extractor,
        )

    checks = [
        ContinuityCheck(config.c1_similarity_threshold, config.c1_top_k, config.c1_min_tokens),
        ContradictionCheck(extractor, FakeLLM(_adjudicator), config.c2_similarity_threshold, config.c2_top_k),
        StyleCheck(repo.get_style_rules()),
    ]
    runner = ReviewRunner(repo=repo, embedder=embedder, config=config, checks=checks)
    return runner.run(draft_path.read_text(encoding="utf-8"), "1010-draft"), repo


@pytest.fixture(scope="module")
def findings(reviewed):
    return reviewed[0].findings


def _for(findings, check):
    return [f for f in findings if f.check == check]


def _cited_episodes(finding):
    return {c["episode_id"] for c in finding.citations if "episode_id" in c}


# --- the corpus is actually loaded ------------------------------------------


def test_corpus_ingested_with_claims(reviewed):
    _, repo = reviewed
    assert len(repo.episodes) == 9
    assert repo.total_segments() > 100
    assert repo.count_claims() > 50, "C2 cannot work without semantic memory"


def test_review_completes(reviewed):
    result, _ = reviewed
    assert result.status == "complete"
    assert all(s["status"] == "complete" for s in result.checks_state.values())


# --- C1-1 continuity --------------------------------------------------------


def test_c1_flags_the_rotterdam_retell(findings):
    c1 = _for(findings, "C1")
    assert c1, "no continuity findings at all"
    assert any(1004 in _cited_episodes(f) for f in c1), (
        f"C1-1 missed; cited episodes were {[_cited_episodes(f) for f in c1]}"
    )


def test_c1_rotterdam_finding_is_an_error_not_a_callback(findings):
    finding = next(f for f in _for(findings, "C1") if 1004 in _cited_episodes(f))
    assert finding.severity == "error"
    assert "no acknowledgment" in finding.message


def test_c1_citation_is_verifiable(findings):
    """An editor must be able to check the claim against a real prior passage."""
    finding = next(f for f in _for(findings, "C1") if 1004 in _cited_episodes(f))
    citation = next(c for c in finding.citations if c["episode_id"] == 1004)
    assert citation["episode_title"] == "The Rotterdam Problem"
    assert citation["quote"]
    assert citation["similarity"] >= E2E_C1_THRESHOLD


def test_c1_does_not_flag_every_segment(findings):
    """A check that fires everywhere carries no information."""
    assert len(_for(findings, "C1")) <= 3


# --- C2-1 and C2-2 contradictions -------------------------------------------


def test_c2_flags_the_ai_act_date_contradiction(findings):
    c2 = _for(findings, "C2")
    assert c2, "no contradiction findings at all"
    dated = [f for f in c2 if 1006 in _cited_episodes(f)]
    assert dated, f"C2-1 missed; cited episodes were {[_cited_episodes(f) for f in c2]}"
    assert any("2027" in f.message for f in dated)


def test_c2_date_finding_quotes_both_claims(findings):
    finding = next(f for f in _for(findings, "C2") if 1006 in _cited_episodes(f))
    citation = finding.citations[0]
    assert "2027" in citation["draft_claim"]
    assert "2026" in citation["prior_claim"]
    assert finding.severity == "error"


def test_c2_flags_the_audit_position_reversal(findings):
    """C2-2: the draft claims the show has always favoured voluntary audits. It has not."""
    audit = [
        f for f in _for(findings, "C2")
        if _cited_episodes(f) & {1002, 1007} and "voluntar" in f.message.lower()
    ]
    assert audit, "C2-2 missed the audit position reversal"


# --- C4 style ---------------------------------------------------------------


@pytest.mark.parametrize(
    "rule_id,label",
    [
        (1, "C4-3 it's not just X, it's Y"),
        (2, "C4-2 delve into"),
        (3, "C4-1 rapidly evolving landscape"),
        (4, "C4-5 tricolon padding"),
        (5, "C4-7 'that said' twice"),
        (7, "C4-6 self-answered question"),
        (9, "C4-4 hollow intensifier"),
        (10, "C4-8 self-summary"),
    ],
)
def test_c4_flags_every_planted_style_violation(findings, rule_id, label):
    assert any(f.rule_id == rule_id for f in _for(findings, "C4")), f"missed {label}"


def test_c4_does_not_flag_the_unplanted_rule(findings):
    assert not any(f.rule_id == 6 for f in _for(findings, "C4"))


# --- expected non-findings (PLANTED-ERRORS.md) ------------------------------


def test_no_finding_cites_the_draft_against_itself(findings):
    """The draft is never ingested, so nothing may cite episode 1010."""
    assert all(1010 not in _cited_episodes(f) for f in findings)


def test_every_finding_carries_a_citation(findings):
    for finding in findings:
        assert finding.citations, f"uncitable finding: {finding.check} {finding.message[:60]}"


def test_every_finding_has_a_known_severity(findings):
    assert {f.severity for f in findings} <= {"error", "warn", "info"}


def test_error_findings_are_the_planted_ones(findings):
    """Errors are what an editor acts on; a spurious one costs the report its credibility."""
    for finding in findings:
        if finding.severity != "error":
            continue
        assert finding.check in {"C1", "C2", "C4"}
        if finding.check == "C4":
            assert finding.rule_id in {1, 2, 3}  # the error-severity style rules


# --- the report -------------------------------------------------------------


def test_report_renders_and_summarizes(reviewed):
    result, _ = reviewed
    report = build_report(result, draft_title="1010-draft")
    assert report["summary"]["total"] == len(result.findings)
    assert report["summary"]["by_check"].keys() <= {"C1", "C2", "C4"}
    assert report["status"] == "complete"


def test_markdown_report_names_the_planted_errors(reviewed):
    result, _ = reviewed
    md = render_markdown(result, draft_title="1010-draft")
    assert "The Rotterdam Problem" in md
    assert "2027" in md
    assert "delve into" in md.lower()


def test_run_is_audited_end_to_end(reviewed):
    _, repo = reviewed
    actions = [a["action"] for a in repo.audit]
    assert "run_started" in actions
    assert "run_completed" in actions
    assert "episode_ingested" in actions
