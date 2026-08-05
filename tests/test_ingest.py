"""Ingest orchestration tests (S0-11), including the FR5 idempotency contract."""

from __future__ import annotations

import pytest
from editorial_brain.config import Config
from editorial_brain.ingest import ingest_many, ingest_script_text
from editorial_brain.script_parser import ScriptParseError

SCRIPT = """---
episode_id: 7
show: SAMPLE
title: An Episode
air_date: 2026-03-01
---

**MAYA ORTIZ:** Opening remarks about container terminals.

**PRIYA RAMAN:** A reply about audit trails and provenance.

**CAL WHITFIELD:** A third turn about labor transitions.
"""

REVISED = SCRIPT.replace("A third turn about labor transitions.", "A rewritten third turn.")


def test_ingest_writes_all_segments(config, embedder, repo):
    result = ingest_script_text(
        SCRIPT, script_key="scripts/SAMPLE/7.md", embedder=embedder, repo=repo, config=config
    )
    assert result.episode_id == 7
    assert result.turns == 3
    assert result.segments_written == 3
    assert repo.count_segments(7) == 3
    assert result.replaced_existing is False


def test_embeddings_align_with_segments(config, embedder, repo):
    ingest_script_text(SCRIPT, script_key="k", embedder=embedder, repo=repo, config=config)
    stored = repo.segments[7]
    # Each stored vector must be the embedding of its own segment text, not a neighbour's.
    for _speaker, _seq, content, vector in stored:
        assert vector == embedder.embed_query(content)


def test_reingest_is_idempotent(config, embedder, repo):
    """FR5: re-running ingest for an episode must not duplicate or accumulate rows."""
    first = ingest_script_text(SCRIPT, script_key="k", embedder=embedder, repo=repo, config=config)
    count_after_first = repo.total_segments()

    second = ingest_script_text(SCRIPT, script_key="k", embedder=embedder, repo=repo, config=config)

    assert repo.total_segments() == count_after_first
    assert second.segments_written == first.segments_written
    assert second.replaced_existing is True


def test_reingest_of_a_shorter_script_leaves_no_orphans(config, embedder, repo):
    """The dangerous case: the rewrite has fewer segments than the original.

    Upserting by (episode_id, seq) would leave the tail of the previous version behind. Wholesale
    replacement is what makes this correct.
    """
    ingest_script_text(SCRIPT, script_key="k", embedder=embedder, repo=repo, config=config)

    shorter = """---
episode_id: 7
show: SAMPLE
title: An Episode
---

**MAYA ORTIZ:** Only one turn now.
"""
    ingest_script_text(shorter, script_key="k", embedder=embedder, repo=repo, config=config)

    assert repo.count_segments(7) == 1
    assert "container terminals" not in " ".join(s[2] for s in repo.segments[7])


def test_reingest_picks_up_edits(config, embedder, repo):
    ingest_script_text(SCRIPT, script_key="k", embedder=embedder, repo=repo, config=config)
    ingest_script_text(REVISED, script_key="k", embedder=embedder, repo=repo, config=config)
    contents = " ".join(s[2] for s in repo.segments[7])
    assert "A rewritten third turn." in contents
    assert "A third turn about labor transitions." not in contents


def test_ingest_writes_an_audit_row(config, embedder, repo):
    ingest_script_text(SCRIPT, script_key="scripts/x.md", embedder=embedder, repo=repo, config=config)
    assert len(repo.audit) == 1
    entry = repo.audit[0]
    assert entry["actor"] == "ingest"
    assert entry["action"] == "episode_ingested"
    assert entry["detail"]["episode_id"] == 7
    assert entry["detail"]["segments"] == 3
    # Chunking parameters are recorded so a later retrieval regression can be traced to a config change.
    assert entry["detail"]["chunk_max_tokens"] == config.chunk_max_tokens


def test_audit_records_replacement_on_second_run(config, embedder, repo):
    ingest_script_text(SCRIPT, script_key="k", embedder=embedder, repo=repo, config=config)
    ingest_script_text(SCRIPT, script_key="k", embedder=embedder, repo=repo, config=config)
    assert repo.audit[1]["detail"]["replaced_existing"] is True
    assert repo.audit[1]["detail"]["previous_segments"] == 3


def test_dimension_mismatch_between_embedder_and_config_is_rejected(embedder, repo):
    bad = Config(embed_dim=1024, chunk_max_tokens=120, chunk_overlap_tokens=20)  # embedder is 8-dim
    with pytest.raises(ValueError, match="EMBED_DIM"):
        ingest_script_text(SCRIPT, script_key="k", embedder=embedder, repo=repo, config=bad)
    assert repo.total_segments() == 0, "nothing should be written on a config mismatch"


def test_unparseable_script_raises_and_writes_nothing(config, embedder, repo):
    with pytest.raises(ScriptParseError):
        ingest_script_text("no front matter, no turns", script_key="k", embedder=embedder, repo=repo, config=config)
    assert repo.total_segments() == 0


def test_batch_ingest_collects_failures_without_losing_good_episodes(config, embedder, repo):
    """FR6: one bad script must not sink a 300-episode backfill."""
    good_a = SCRIPT
    good_b = SCRIPT.replace("episode_id: 7", "episode_id: 8")
    bad = "this is not a script"

    results, failures = ingest_many(
        [("a.md", good_a), ("bad.md", bad), ("b.md", good_b)],
        embedder=embedder,
        repo=repo,
        config=config,
    )

    assert len(results) == 2
    assert {r.episode_id for r in results} == {7, 8}
    assert len(failures) == 1
    assert failures[0]["script_key"] == "bad.md"
    assert "ScriptParseError" in failures[0]["error"]


def test_batch_ingest_can_fail_fast_when_asked(config, embedder, repo):
    with pytest.raises(ScriptParseError):
        ingest_many(
            [("bad.md", "nope"), ("a.md", SCRIPT)],
            embedder=embedder,
            repo=repo,
            config=config,
            stop_on_error=True,
        )
