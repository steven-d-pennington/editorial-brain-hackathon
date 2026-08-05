"""C2 contradiction check tests (S1-07, FR8-C2, ADR-004)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from conftest import BagOfWordsEmbedder, FakeLLM
from editorial_brain.chunking import SegmentDraft
from editorial_brain.claims import ExtractedClaim
from editorial_brain.db import ClaimHit
from editorial_brain.prompts import ADJUDICATION_SYSTEM
from editorial_brain.review.contradiction import (
    ContradictionCheck,
    _is_collective_history_claim,
    _is_collective_scope_claim,
    _retrieval_query_text,
    parse_verdict,
)


class StubRepo:
    def __init__(self, hits: list[ClaimHit]) -> None:
        self.hits = hits
        self.searches = 0
        self.limits = []

    def search_claims(self, embedding, limit=5, exclude_episode_ids=()):
        self.searches += 1
        self.limits.append(limit)
        return self.hits[:limit]


class StubExtractor:
    def __init__(self, claims, raises=False) -> None:
        self.claims = claims
        self.raises = raises

    def extract(self, content, speaker):
        if self.raises:
            raise RuntimeError("model unavailable")
        return list(self.claims)


def _claim_hit(similarity: float, episode_id: int = 1006, text: str = "The obligations take effect in August 2026.", stance="asserted") -> ClaimHit:
    return ClaimHit(
        claim_id="c1",
        segment_id="s1",
        episode_id=episode_id,
        episode_title="The Brussels Effect, Revisited",
        speaker="THEO LINDQVIST",
        claim_text=text,
        stance=stance,
        distance=(2 * (1 - similarity)) ** 0.5,
    )


DRAFT_CLAIM = ExtractedClaim(claim_text="The obligations take effect in 2027.", stance="asserted")


def _ctx(repo):
    return SimpleNamespace(
        draft_segments=[SegmentDraft(speaker="THEO LINDQVIST", seq=5, content="The obligations take effect in 2027, so there is more runway.")],
        repo=repo,
        embedder=BagOfWordsEmbedder(),
    )


def _llm(verdict="contradiction", confidence=0.9, reason="Different effective dates."):
    return FakeLLM(lambda prompt, action: json.dumps({"verdict": verdict, "confidence": confidence, "reason": reason}))


def _collective_llm(*candidate_numbers: int):
    return FakeLLM(
        lambda prompt, action: json.dumps(
            {
                "contradictions": [
                    {"candidate": number, "confidence": 0.9, "reason": "Prior position refutes always."}
                    for number in candidate_numbers
                ]
            }
        )
    )


def _check(repo, llm=None, claims=(DRAFT_CLAIM,), threshold=0.7, top_k=5) -> ContradictionCheck:
    return ContradictionCheck(
        extractor=StubExtractor(list(claims)), llm=llm or _llm(), threshold=threshold, top_k=top_k
    )


# --- verdict parsing --------------------------------------------------------


@pytest.mark.parametrize("verdict", ["contradiction", "consistent", "unrelated"])
def test_valid_verdicts_parse(verdict):
    assert parse_verdict({"verdict": verdict, "confidence": 0.5})[0] == verdict


def test_verdict_is_case_insensitive():
    assert parse_verdict({"verdict": "CONTRADICTION"})[0] == "contradiction"


def test_unknown_verdict_becomes_unrelated():
    """Guessing would fabricate a contradiction in a report the editor is meant to trust."""
    assert parse_verdict({"verdict": "maybe?"})[0] == "unrelated"


def test_confidence_is_clamped():
    assert parse_verdict({"verdict": "consistent", "confidence": 5})[1] == 1.0
    assert parse_verdict({"verdict": "consistent", "confidence": -2})[1] == 0.0


def test_non_numeric_confidence_defaults_to_zero():
    assert parse_verdict({"verdict": "consistent", "confidence": "high"})[1] == 0.0


def test_non_object_payload_is_an_error():
    from editorial_brain.llm import LLMError

    with pytest.raises(LLMError):
        parse_verdict(["contradiction"])


# --- the check ---------------------------------------------------------------


def test_contradiction_verdict_produces_an_error_finding():
    repo = StubRepo([_claim_hit(0.85)])
    findings = _check(repo).run_unit(_ctx(repo), 0)
    assert len(findings) == 1
    assert findings[0].check == "C2"
    assert findings[0].severity == "error"
    assert "episode 1006" in findings[0].message


def test_consistent_verdict_produces_nothing():
    repo = StubRepo([_claim_hit(0.85)])
    findings = _check(repo, llm=_llm(verdict="consistent")).run_unit(_ctx(repo), 0)
    assert findings == []


def test_unrelated_verdict_produces_nothing():
    repo = StubRepo([_claim_hit(0.85)])
    assert _check(repo, llm=_llm(verdict="unrelated")).run_unit(_ctx(repo), 0) == []


def test_candidates_below_threshold_never_reach_the_model():
    """Retrieval is a cost filter here — the whole point is not paying to adjudicate noise."""
    repo = StubRepo([_claim_hit(0.4)])
    llm = _llm()
    check = _check(repo, llm=llm, threshold=0.7)
    assert check.run_unit(_ctx(repo), 0) == []
    assert llm.calls == []


def test_collective_history_claim_uses_atomic_query_and_bounded_top_k_without_cutoff():
    claim = ExtractedClaim(
        claim_text="On this show, we have always said that model audits should stay voluntary.",
        stance="asserted",
    )
    repo = StubRepo([_claim_hit(0.2, 1007, text="Mandatory audits are necessary.")])

    class RecordingEmbedder(BagOfWordsEmbedder):
        def __init__(self):
            super().__init__()
            self.queries = []

        def embed_query(self, text):
            self.queries.append(text)
            return super().embed_query(text)

    ctx = _ctx(repo)
    ctx.embedder = RecordingEmbedder()
    llm = _collective_llm(1)
    findings = _check(repo, llm=llm, claims=[claim], threshold=0.7).run_unit(ctx, 0)

    assert len(findings) == 1
    assert ctx.embedder.queries == ["model audits should stay voluntary."]
    assert repo.searches == 1
    assert repo.limits == [10]
    assert [call[0] for call in llm.calls] == ["collective_history_adjudication"]


def test_collective_history_is_judged_once_as_a_candidate_set():
    claim = ExtractedClaim(
        claim_text="On this show, we have always opposed mandatory model audits.",
        stance="asserted",
    )
    hits = [
        _claim_hit(0.4, 1002, text="Mandatory model audits are necessary."),
        _claim_hit(0.2, 1007, text="Independent audits should be mandatory."),
    ]
    llm = _collective_llm(1, 2)
    repo = StubRepo(hits)

    findings = _check(repo, llm=llm, claims=[claim], threshold=0.7).run_unit(_ctx(repo), 0)

    assert len(llm.calls) == 1
    assert "1. PRIOR speaker:" in llm.calls[0][1]
    assert "2. PRIOR speaker:" in llm.calls[0][1]
    assert {citation["episode_id"] for citation in findings[0].citations} == {1002, 1007}


def test_collective_history_never_fabricates_out_of_range_or_duplicate_citations():
    claim = ExtractedClaim(
        claim_text="The show has always opposed mandatory model audits.", stance="asserted"
    )
    repo = StubRepo([_claim_hit(0.2, 1007, text="Mandatory audits are necessary.")])
    llm = FakeLLM(
        lambda prompt, action: json.dumps(
            {
                "contradictions": [
                    {"candidate": 0, "confidence": 1, "reason": "invalid"},
                    {"candidate": 2, "confidence": 1, "reason": "invalid"},
                    {"candidate": True, "confidence": 1, "reason": "invalid"},
                    {"candidate": 1, "confidence": 0.8, "reason": "valid"},
                    {"candidate": 1, "confidence": 0.9, "reason": "duplicate"},
                ]
            }
        )
    )

    findings = _check(repo, llm=llm, claims=[claim]).run_unit(_ctx(repo), 0)

    assert len(findings) == 1
    assert len(findings[0].citations) == 1
    assert findings[0].citations[0]["episode_id"] == 1007


def test_personal_claim_still_applies_similarity_cutoff():
    claim = ExtractedClaim(claim_text="I support voluntary model audits.", stance="asserted")
    repo = StubRepo([_claim_hit(0.2, 1007, text="Mandatory audits are necessary.")])

    assert _check(repo, claims=[claim], threshold=0.7).run_unit(_ctx(repo), 0) == []
    assert repo.limits == [5]


def test_collective_scope_detection_is_explicit_not_inferred_from_first_person():
    assert _is_collective_history_claim("On this show, we have always opposed the policy.")
    assert _is_collective_scope_claim("Our panel agreed that the policy was wrong.")
    assert not _is_collective_history_claim("Our panel agreed that the policy was wrong.")
    assert not _is_collective_history_claim(
        "On this show, the position is that bargaining happens before deployment."
    )
    assert not _is_collective_history_claim("I have always opposed the policy.")
    assert _retrieval_query_text("I have always opposed the policy.") == (
        "I have always opposed the policy."
    )


def test_collective_history_prompt_keeps_guest_positions_out_of_show_scope():
    assert 'guest\'s personal position, the verdict MUST be "unrelated"' in ADJUDICATION_SYSTEM


def test_adjudication_prompt_does_not_turn_past_and_present_states_into_a_contradiction():
    assert "Compare the time scope before comparing propositions" in ADJUDICATION_SYSTEM
    assert 'Different process architectures at different times MUST be "consistent"' in (
        ADJUDICATION_SYSTEM
    )
    assert "Do not erase temporal qualifiers" in ADJUDICATION_SYSTEM


def test_every_qualifying_candidate_is_adjudicated():
    hits = [_claim_hit(0.9, 1006), _claim_hit(0.85, 1002, text="Audits must be mandatory.")]
    repo = StubRepo(hits)
    llm = _llm()
    findings = _check(repo, llm=llm, threshold=0.7).run_unit(_ctx(repo), 0)
    assert len(llm.calls) == 2
    # One finding per draft claim, every contradicting source cited on it — the editor has one
    # thing to fix, not one per source.
    assert len(findings) == 1
    assert {c["episode_id"] for c in findings[0].citations} == {1006, 1002}


def test_adjudication_prompt_carries_both_speakers():
    repo = StubRepo([_claim_hit(0.9)])
    llm = _llm()
    _check(repo, llm=llm).run_unit(_ctx(repo), 0)

    prompt = llm.calls[0][1]
    assert "DRAFT speaker: THEO LINDQVIST" in prompt
    assert "PRIOR speaker: THEO LINDQVIST" in prompt


def test_multiple_sources_are_named_in_the_message():
    hits = [_claim_hit(0.9, 1006), _claim_hit(0.85, 1002, text="Audits must be mandatory.")]
    repo = StubRepo(hits)
    message = _check(repo, threshold=0.7).run_unit(_ctx(repo), 0)[0].message
    assert "episodes 1002, 1006" in message
    assert "1 further contradicting claim" in message


def test_a_claim_contradicting_nothing_produces_no_finding():
    hits = [_claim_hit(0.9, 1006), _claim_hit(0.85, 1002)]
    repo = StubRepo(hits)
    assert _check(repo, llm=_llm(verdict="consistent"), threshold=0.7).run_unit(_ctx(repo), 0) == []


def test_retracted_draft_claims_are_skipped():
    """A claim the draft itself walks back is not the show contradicting itself."""
    repo = StubRepo([_claim_hit(0.9)])
    llm = _llm()
    check = _check(repo, llm=llm, claims=[ExtractedClaim(claim_text="We were wrong.", stance="retracted")])
    assert check.run_unit(_ctx(repo), 0) == []
    assert llm.calls == []


def test_citation_carries_both_claim_texts():
    repo = StubRepo([_claim_hit(0.85)])
    citation = _check(repo).run_unit(_ctx(repo), 0)[0].citations[0]
    assert citation["draft_claim"] == "The obligations take effect in 2027."
    assert citation["prior_claim"] == "The obligations take effect in August 2026."
    assert citation["episode_id"] == 1006
    assert citation["adjudication_confidence"] == pytest.approx(0.9)


def test_message_quotes_both_sides():
    repo = StubRepo([_claim_hit(0.85)])
    message = _check(repo).run_unit(_ctx(repo), 0)[0].message
    assert "2027" in message and "August 2026" in message


def test_adjudication_reason_is_included():
    repo = StubRepo([_claim_hit(0.85)])
    assert "Different effective dates." in _check(repo).run_unit(_ctx(repo), 0)[0].message


def test_extraction_failure_skips_the_segment_without_aborting():
    repo = StubRepo([_claim_hit(0.9)])
    check = ContradictionCheck(extractor=StubExtractor([], raises=True), llm=_llm(), threshold=0.7, top_k=5)
    assert check.run_unit(_ctx(repo), 0) == []


def test_adjudication_failure_skips_the_pair_without_aborting():
    def explode(prompt, action):
        raise RuntimeError("bedrock is having a day")

    repo = StubRepo([_claim_hit(0.9)])
    check = _check(repo, llm=FakeLLM(explode))
    assert check.run_unit(_ctx(repo), 0) == []


def test_malformed_adjudication_response_is_survivable():
    repo = StubRepo([_claim_hit(0.9)])
    assert _check(repo, llm=FakeLLM(lambda p, a: "I think they disagree, honestly")).run_unit(_ctx(repo), 0) == []


def test_uses_the_adjudication_action_for_audit():
    repo = StubRepo([_claim_hit(0.85)])
    llm = _llm()
    _check(repo, llm=llm).run_unit(_ctx(repo), 0)
    assert llm.calls[0][0] == "contradiction_adjudication"


def test_finalize_produces_nothing():
    repo = StubRepo([])
    assert _check(repo).finalize(_ctx(repo)) == []
