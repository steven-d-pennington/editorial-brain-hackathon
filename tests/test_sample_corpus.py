"""Sample corpus integrity (S0-09).

These tests protect the demo. The planted errors in the draft are the thing a judge is shown; if an
edit to the corpus quietly removes the contradiction the draft contradicts, the demo stops proving
anything and nothing else would catch it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import REPO_ROOT, SAMPLE_DRAFTS, SAMPLE_EPISODES
from editorial_brain.chunking import build_segments
from editorial_brain.ingest import ingest_many
from editorial_brain.script_parser import parse_script

DRAFT = SAMPLE_DRAFTS / "1010-draft.md"
SECOND_DEMO_DRAFT = SAMPLE_DRAFTS / "1011-draft.md"
QUERIES = REPO_ROOT / "sample-corpus" / "retrieval-queries.json"


def _parse(path: Path):
    return parse_script(path.read_text(encoding="utf-8"), source_key=path.name)


# --- corpus shape ----------------------------------------------------------


def test_corpus_has_enough_episodes(sample_episode_paths):
    """PRD §10 asks for 8-10 synthetic episodes."""
    assert 8 <= len(sample_episode_paths) <= 10


def test_every_episode_parses(sample_episode_paths):
    for path in sample_episode_paths:
        parsed = _parse(path)
        assert parsed.turns, f"{path.name} produced no turns"


def test_episode_ids_are_unique_and_match_filenames(sample_episode_paths):
    ids = []
    for path in sample_episode_paths:
        parsed = _parse(path)
        assert str(parsed.meta.episode_id) == path.stem, f"{path.name} disagrees with its episode_id"
        ids.append(parsed.meta.episode_id)
    assert len(ids) == len(set(ids))


def test_all_episodes_are_marked_sample(sample_episode_paths):
    """The real corpus must never be committed (PRD §2, §10) — SAMPLE is the marker."""
    for path in sample_episode_paths:
        assert _parse(path).meta.show == "SAMPLE"


def test_speakers_are_the_documented_panel(sample_episode_paths):
    known = {"MAYA ORTIZ", "THEO LINDQVIST", "PRIYA RAMAN", "CAL WHITFIELD"}
    for path in sample_episode_paths:
        for turn in _parse(path).turns:
            assert turn.speaker in known, f"{path.name}: unexpected speaker {turn.speaker!r}"


def test_episodes_chunk_into_a_reasonable_number_of_segments(sample_episode_paths, config):
    for path in sample_episode_paths:
        segments = build_segments(_parse(path), config.chunk_max_tokens, config.chunk_overlap_tokens)
        assert len(segments) >= 5, f"{path.name} is too thin to retrieve against"


# --- the draft and its planted errors --------------------------------------


def test_draft_parses_and_is_not_in_the_episodes_directory():
    parsed = _parse(DRAFT)
    assert parsed.meta.episode_id == 1010
    assert not (SAMPLE_EPISODES / "1010-draft.md").exists(), (
        "the draft must not sit in episodes/ — ingesting it would let it match itself"
    )


def test_draft_html_comment_is_not_treated_as_speech():
    text = " ".join(t.text for t in _parse(DRAFT).turns)
    assert "planted errors" not in text.lower()


@pytest.mark.parametrize(
    "needle,why",
    [
        ("Port of Rotterdam", "C1-1 continuity repeat"),
        ("take effect in 2027", "C2-1 wrong AI Act date"),
        ("stay voluntary", "C2-2 reversed audit position"),
        ("ship it and find out", "C3-1 Priya out of character"),
        ("In today's rapidly evolving", "C4-1 style rule 3"),
        ("delve into", "C4-2 style rule 2"),
        ("not just a labor story", "C4-3 style rule 1"),
        ("crucial", "C4-4 style rule 9"),
        ("Faster, cheaper, and more standardized", "C4-5 style rule 4"),
        ("So what does that tell us?", "C4-6 style rule 7"),
        ("in short", "C4-8 style rule 10"),
    ],
)
def test_planted_error_is_present_in_the_draft(needle, why):
    assert needle in DRAFT.read_text(encoding="utf-8"), f"planted error missing: {why}"


def test_that_said_appears_twice_for_rule_5():
    assert DRAFT.read_text(encoding="utf-8").count("That said") == 2


@pytest.mark.parametrize(
    "episode,needle,why",
    [
        (1006, "August 2026", "C2-1 needs the correct date asserted in the archive"),
        (1002, "mandatory and third-party", "C2-2 needs the real audit position in the archive"),
        (1007, "I've moved on this", "C2-2 secondary source: the position change"),
        (1004, "twelve percent", "C1-1 needs the original Rotterdam coverage"),
        (1004, "five-year transition fund", "C1-1 corroborating detail"),
        (1005, "provenance", "C3-1 needs Priya's established provenance stance"),
        (1008, "public good with private", "the second demo needs Theo's opposite C2 claim"),
        (1003, "not an independent check", "the second demo aligns on model checks"),
    ],
)
def test_contradiction_source_exists_in_the_archive(episode, needle, why):
    text = (SAMPLE_EPISODES / f"{episode}.md").read_text(encoding="utf-8")
    assert needle in text, f"{why} — '{needle}' missing from episode {episode}"


def test_planted_errors_manifest_exists_and_covers_every_check():
    manifest = (REPO_ROOT / "sample-corpus" / "PLANTED-ERRORS.md").read_text(encoding="utf-8")
    for check in ("C1", "C2", "C3", "C4"):
        assert f"## {check}" in manifest, f"manifest does not document {check}"


def test_second_demo_draft_parses_and_stays_out_of_aired_memory():
    parsed = _parse(SECOND_DEMO_DRAFT)
    assert parsed.meta.episode_id == 1011
    assert len(parsed.turns) == 7
    assert not (SAMPLE_EPISODES / "1011-draft.md").exists(), (
        "the second locked demo draft must never be ingested as an aired episode"
    )


def test_second_demo_comment_is_not_treated_as_speech():
    text = " ".join(turn.text for turn in _parse(SECOND_DEMO_DRAFT).turns)
    assert "second locked demo" not in text.lower()
    assert "do not ingest" not in text.lower()


@pytest.mark.parametrize(
    "needle,why",
    [
        ("forty to nine", "C1 continuity repeat from episode 1003"),
        ("private good with public costs", "C2 reversal of episode 1008"),
        ("The reality is", "C4 rule 6"),
        ("same vendor — and that", "C4 rule 8"),
    ],
)
def test_second_demo_planted_error_is_present(needle, why):
    assert needle in SECOND_DEMO_DRAFT.read_text(encoding="utf-8"), (
        f"second demo planted error missing: {why}"
    )


def test_second_demo_manifest_pins_distinct_archive_sources():
    manifest = (REPO_ROOT / "sample-corpus" / "PLANTED-ERRORS-1011.md").read_text(
        encoding="utf-8"
    )
    for check in ("C1", "C2", "C4"):
        assert f"## {check}" in manifest
    assert "episode 1003" in manifest
    assert "episode 1008" in manifest
    assert "episode 1011" in manifest


# --- retrieval query set ---------------------------------------------------


def test_retrieval_queries_reference_real_episodes(sample_episode_paths):
    known = {_parse(p).meta.episode_id for p in sample_episode_paths}
    spec = json.loads(QUERIES.read_text(encoding="utf-8"))
    assert len(spec["queries"]) >= 10
    for q in spec["queries"]:
        assert q["expect_episode_id"] in known, f"{q['id']} expects an episode that does not exist"


def test_retrieval_query_ids_are_unique():
    spec = json.loads(QUERIES.read_text(encoding="utf-8"))
    ids = [q["id"] for q in spec["queries"]]
    assert len(ids) == len(set(ids))


def test_queries_are_paraphrases_not_quotations(sample_episode_paths):
    """A query copied verbatim from the corpus measures string matching, not retrieval.

    Checked as an 8-word shingle overlap: if any 8 consecutive words of a query appear verbatim in
    an episode, the query is too close to the source to be evidence.
    """
    corpus = " ".join(p.read_text(encoding="utf-8") for p in sample_episode_paths).lower()
    corpus = " ".join(corpus.split())

    for q in json.loads(QUERIES.read_text(encoding="utf-8"))["queries"]:
        words = " ".join(q["query"].lower().split()).split()
        for i in range(len(words) - 7):
            shingle = " ".join(words[i : i + 8])
            assert shingle not in corpus, f"{q['id']} quotes the corpus: {shingle!r}"


def test_planted_continuity_queries_cover_the_c1_and_c2_sources():
    spec = json.loads(QUERIES.read_text(encoding="utf-8"))
    planted = {q["expect_episode_id"] for q in spec["queries"] if q.get("planted_continuity")}
    assert {1002, 1004, 1006, 1007} <= planted


# --- end-to-end over the real corpus, with fakes ---------------------------


def test_full_corpus_ingests_and_reingest_is_idempotent(sample_episode_paths, config, embedder, repo):
    scripts = [(f"scripts/SAMPLE/{p.name}", p.read_text(encoding="utf-8")) for p in sample_episode_paths]

    results, failures = ingest_many(scripts, embedder=embedder, repo=repo, config=config)
    assert not failures
    assert len(results) == len(sample_episode_paths)
    first_total = repo.total_segments()
    assert first_total > 50, "corpus should produce a meaningful number of segments"

    results2, failures2 = ingest_many(scripts, embedder=embedder, repo=repo, config=config)
    assert not failures2
    assert repo.total_segments() == first_total, "re-ingest changed the row count (FR5)"
    assert all(r.replaced_existing for r in results2)
