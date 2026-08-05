"""Claim extraction tests (S1-04, FR4)."""

from __future__ import annotations

import json

import pytest
from conftest import FakeLLM
from editorial_brain.chunking import SegmentDraft
from editorial_brain.claims import (
    ExtractedClaim,
    LLMClaimExtractor,
    extract_for_segments,
    parse_claims,
)
from editorial_brain.llm import LLMError
from editorial_brain.prompts import CLAIM_EXTRACTION_SYSTEM

CLAIM = {"claim_text": "The obligations take effect in August 2026.", "entities": ["EU AI Act"], "stance": "asserted"}


# --- parsing ----------------------------------------------------------------


def test_parses_a_bare_array():
    claims = parse_claims([CLAIM], max_claims=5)
    assert len(claims) == 1
    assert claims[0].claim_text.startswith("The obligations")
    assert claims[0].entities == ["EU AI Act"]
    assert claims[0].stance == "asserted"


@pytest.mark.parametrize("key", ["claims", "results", "items"])
def test_accepts_a_wrapped_array(key):
    """Models add wrappers. Failing the segment over one would lose real claims."""
    assert len(parse_claims({key: [CLAIM]}, max_claims=5)) == 1


def test_accepts_a_single_bare_object():
    assert len(parse_claims(CLAIM, max_claims=5)) == 1


def test_empty_array_is_valid():
    assert parse_claims([], max_claims=5) == []


def test_respects_the_claim_cap():
    payload = [dict(CLAIM, claim_text=f"Claim {i}.") for i in range(20)]
    assert len(parse_claims(payload, max_claims=3)) == 3


@pytest.mark.parametrize("stance", ["asserted", "speculated", "retracted"])
def test_valid_stances_survive(stance):
    assert parse_claims([dict(CLAIM, stance=stance)], max_claims=5)[0].stance == stance


def test_stance_is_case_insensitive():
    assert parse_claims([dict(CLAIM, stance="ASSERTED")], max_claims=5)[0].stance == "asserted"


def test_unrecognized_stance_drops_the_claim():
    """Guessing a stance would put a wrong claim into semantic memory, which C2 then cites."""
    assert parse_claims([dict(CLAIM, stance="probably-true")], max_claims=5) == []


def test_missing_stance_defaults_to_asserted():
    assert parse_claims([{"claim_text": "A claim."}], max_claims=5)[0].stance == "asserted"


def test_empty_claim_text_is_dropped():
    assert parse_claims([{"claim_text": "   ", "stance": "asserted"}], max_claims=5) == []


def test_non_dict_items_are_skipped():
    assert len(parse_claims(["a string", CLAIM, None], max_claims=5)) == 1


def test_string_entities_are_wrapped():
    assert parse_claims([dict(CLAIM, entities="EU")], max_claims=5)[0].entities == ["EU"]


def test_entities_are_bounded():
    payload = [dict(CLAIM, entities=[f"e{i}" for i in range(50)])]
    assert len(parse_claims(payload, max_claims=5)[0].entities) == 12


def test_non_list_payload_is_an_error():
    with pytest.raises(LLMError):
        parse_claims("not a list", max_claims=5)


# --- extractor --------------------------------------------------------------


def _extractor(payload, **kw) -> LLMClaimExtractor:
    llm = FakeLLM(lambda prompt, action: json.dumps(payload))
    return LLMClaimExtractor(llm, **kw)


def test_extractor_returns_parsed_claims():
    claims = _extractor([CLAIM]).extract(
        "A segment long enough to clear the minimum-token floor, about the AI Act obligations.", "THEO"
    )
    assert len(claims) == 1


def test_short_segments_skip_the_model_entirely():
    """At ~120 segments per episode over a 300-episode backfill, this filter is most of the bill."""
    extractor = _extractor([CLAIM], min_tokens=15)
    assert extractor.extract("Right, exactly.", "MAYA") == []
    assert extractor.llm.calls == []


def test_extraction_uses_the_claim_extraction_action_for_audit():
    extractor = _extractor([CLAIM])
    extractor.extract("A sufficiently long segment about obligations and dates and things.", "THEO")
    assert extractor.llm.calls[0][0] == "claim_extraction"


def test_extraction_contract_preserves_explicit_policy_positions():
    prompt = CLAIM_EXTRACTION_SYSTEM.format(max_claims=5)
    assert "explicit policy recommendation" in prompt
    assert "including clear\n  policy positions" in prompt
    assert "value\njudgment" not in prompt


def test_extraction_contract_preserves_collective_show_history_scope():
    prompt = CLAIM_EXTRACTION_SYSTEM.format(max_claims=5)
    assert '"on this show"' in prompt
    assert '"we have always/never said"' in prompt
    assert "collective historical claim to a named speaker's personal preference" in prompt
    assert "Split a policy position from its causal rationale" in prompt
    assert "do not combine\n               them into one retrieval query" in prompt


def test_speaker_is_passed_to_the_model():
    extractor = _extractor([CLAIM])
    extractor.extract("A sufficiently long segment about obligations and dates and things.", "PRIYA RAMAN")
    assert "PRIYA RAMAN" in extractor.llm.calls[0][1]


# --- batch over segments ----------------------------------------------------


class _Flaky:
    def __init__(self, fail_on: set[str]) -> None:
        self.fail_on = fail_on
        self.seen: list[str] = []

    def extract(self, content: str, speaker: str):
        self.seen.append(content)
        if content in self.fail_on:
            raise LLMError("model said something unparseable")
        return [ExtractedClaim(claim_text=f"claim from {content[:10]}")]


def _segments(*texts):
    return [SegmentDraft(speaker="MAYA", seq=i, content=t) for i, t in enumerate(texts)]


def test_results_are_parallel_to_segments():
    extractor = _Flaky(fail_on=set())
    out = extract_for_segments(extractor, _segments("alpha", "beta", "gamma"))
    assert len(out) == 3
    assert all(len(claims) == 1 for claims in out)


def test_one_failed_segment_does_not_sink_the_episode():
    """A 300-episode backfill must not lose 299 episodes to one bad model response."""
    extractor = _Flaky(fail_on={"beta"})
    out = extract_for_segments(extractor, _segments("alpha", "beta", "gamma"))
    assert [len(c) for c in out] == [1, 0, 1]


def test_failures_can_be_made_fatal_when_wanted():
    extractor = _Flaky(fail_on={"beta"})
    with pytest.raises(LLMError):
        extract_for_segments(extractor, _segments("alpha", "beta"), on_error="raise")
