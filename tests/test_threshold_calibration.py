from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from scripts.calibrate_thresholds import analyze, run_probe


ROOT = Path(__file__).resolve().parents[1]


class FakeEmbedder:
    def embed_query(self, text: str) -> list[float]:
        return [float(len(text))]


class FakeRepo:
    def search_segments(self, vector, limit=10):
        del vector
        return [
            SimpleNamespace(episode_id=1004, similarity=0.74),
            SimpleNamespace(episode_id=1005, similarity=0.51),
        ][:limit]

    def search_claims(self, vector, limit=10):
        del vector
        return [
            SimpleNamespace(episode_id=1006, similarity=0.63),
            SimpleNamespace(episode_id=1002, similarity=0.58),
            SimpleNamespace(episode_id=1007, similarity=0.55),
        ][:limit]


def test_probe_records_ranked_candidates_without_source_text():
    result = run_probe(
        {
            "id": "c2",
            "check": "C2",
            "mode": "positive",
            "text": "synthetic query",
            "expected_episode_ids": [1006, 1007],
        },
        FakeRepo(),
        FakeEmbedder(),
        diagnostic_k=10,
    )
    assert result["expected_hits"]["1006"]["rank"] == 1
    assert result["expected_hits"]["1007"]["rank"] == 3
    assert set(result["candidates"][0]) == {"rank", "episode_id", "similarity"}


def test_analysis_selects_midpoint_for_c1_and_inclusive_floor_for_c2():
    results = [
        {
            "check": "C1",
            "mode": "positive",
            "expected_hits": {"1004": {"rank": 1, "similarity": 0.74}},
            "candidates": [],
        },
        {
            "check": "C1",
            "mode": "negative",
            "expected_hits": {},
            "candidates": [{"rank": 1, "episode_id": 1005, "similarity": 0.51}],
        },
        {
            "check": "C2",
            "mode": "positive",
            "expected_hits": {
                "1002": {"rank": 2, "similarity": 0.58},
                "1007": {"rank": 5, "similarity": 0.554},
            },
            "candidates": [],
        },
    ]
    measured = analyze(results)
    assert measured["calibration_passed"] is True
    assert measured["c1"]["recommended_threshold"] == 0.62
    assert measured["c2"]["recommended_threshold"] == 0.55
    assert measured["required_top_k"] == 5


def test_calibration_spec_matches_the_planted_source_contract():
    spec = json.loads(
        (ROOT / "sample-corpus" / "threshold-calibration.json").read_text(encoding="utf-8")
    )
    probes = {probe["id"]: probe for probe in spec["probes"]}
    assert probes["C1-rotterdam-repeat"]["expected_episode_ids"] == [1004]
    assert probes["C1-provenance-vocabulary-only"]["mode"] == "negative"
    assert probes["C2-ai-act-date"]["expected_episode_ids"] == [1006]
    assert probes["C2-voluntary-audits"]["expected_episode_ids"] == [1002, 1007]
