"""Config validation and the pure parts of the database layer.

The SQL itself needs a cluster, but vector formatting and similarity conversion are pure functions
that findings cite (PRD §6 finding shape), so they are worth pinning down here.
"""

from __future__ import annotations

import math

import pytest
from editorial_brain.config import Config, ConfigError
from editorial_brain.db import SegmentHit, format_vector


# --- config ----------------------------------------------------------------


def test_defaults_are_self_consistent():
    Config().validate()  # must not raise


def test_overlap_at_or_above_max_is_rejected():
    """Equal or greater overlap means chunking never advances — reject it at config time."""
    with pytest.raises(ConfigError, match="less than"):
        Config(chunk_max_tokens=100, chunk_overlap_tokens=100).validate()
    with pytest.raises(ConfigError, match="less than"):
        Config(chunk_max_tokens=100, chunk_overlap_tokens=150).validate()


def test_negative_overlap_is_rejected():
    with pytest.raises(ConfigError):
        Config(chunk_max_tokens=100, chunk_overlap_tokens=-1).validate()


@pytest.mark.parametrize("field", ["chunk_max_tokens", "embed_dim", "embed_batch_size"])
def test_nonpositive_values_are_rejected(field):
    with pytest.raises(ConfigError):
        Config(**{field: 0, "chunk_overlap_tokens": 0}).validate()


def test_from_env_reads_overrides(monkeypatch):
    monkeypatch.setenv("CHUNK_MAX_TOKENS", "256")
    monkeypatch.setenv("CHUNK_OVERLAP_TOKENS", "32")
    monkeypatch.setenv("BEDROCK_EMBED_MODEL_ID", "cohere.embed-english-v3")
    cfg = Config.from_env()
    assert cfg.chunk_max_tokens == 256
    assert cfg.chunk_overlap_tokens == 32
    assert cfg.embed_model_id == "cohere.embed-english-v3"


def test_from_env_rejects_non_numeric(monkeypatch):
    monkeypatch.setenv("CHUNK_MAX_TOKENS", "lots")
    with pytest.raises(ConfigError, match="CHUNK_MAX_TOKENS"):
        Config.from_env()


def test_from_env_validates_the_combination(monkeypatch):
    monkeypatch.setenv("CHUNK_MAX_TOKENS", "64")
    monkeypatch.setenv("CHUNK_OVERLAP_TOKENS", "64")
    with pytest.raises(ConfigError):
        Config.from_env()


# --- vector formatting -----------------------------------------------------


def test_format_vector_matches_the_literal_syntax():
    assert format_vector([1.0, 2.5]) == "[1.0,2.5]"


def test_format_vector_has_no_whitespace():
    out = format_vector([0.1] * 10)
    assert " " not in out
    assert out.startswith("[") and out.endswith("]")


def test_format_vector_coerces_ints():
    assert format_vector([1, 2, 3]) == "[1.0,2.0,3.0]"


def test_format_vector_round_trips_precision():
    values = [0.123456789, -0.987654321]
    parsed = [float(x) for x in format_vector(values).strip("[]").split(",")]
    assert parsed == values


# --- similarity ------------------------------------------------------------


def _hit(distance: float) -> SegmentHit:
    return SegmentHit(
        segment_id="s", episode_id=1, speaker="MAYA", seq=0, content="c", distance=distance
    )


def test_identical_vectors_score_one():
    assert _hit(0.0).similarity == pytest.approx(1.0)


def test_orthogonal_unit_vectors_score_zero():
    """L2 distance between orthogonal unit vectors is sqrt(2); cosine similarity is 0."""
    assert _hit(math.sqrt(2)).similarity == pytest.approx(0.0, abs=1e-9)


def test_opposite_unit_vectors_score_minus_one():
    assert _hit(2.0).similarity == pytest.approx(-1.0)


def test_similarity_decreases_as_distance_grows():
    sims = [_hit(d).similarity for d in (0.0, 0.5, 1.0, 1.4)]
    assert sims == sorted(sims, reverse=True)
