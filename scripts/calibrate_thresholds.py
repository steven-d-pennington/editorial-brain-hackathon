#!/usr/bin/env python3
"""Measure live C1/C2 retrieval bands against the synthetic planted-error contract.

This harness makes one Titan embedding request per declared probe, then performs read-only vector
queries against the existing CockroachDB corpus. It does not run Claude adjudication and does not
write database rows. The final review remains the acceptance test; this tool selects defensible
candidate thresholds rather than guessing them.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from editorial_brain.config import Config  # noqa: E402
from editorial_brain.db import CockroachRepository, connect  # noqa: E402
from editorial_brain.embeddings import BedrockEmbedder  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SPEC = ROOT / "sample-corpus" / "threshold-calibration.json"


def _floor_hundredth(value: float) -> float:
    return math.floor((value + 1e-9) * 100) / 100


def run_probe(
    probe: dict[str, Any], repo: Any, embedder: Any, *, diagnostic_k: int
) -> dict[str, Any]:
    vector = embedder.embed_query(str(probe["text"]))
    hits = (
        repo.search_segments(vector, limit=diagnostic_k)
        if probe["check"] == "C1"
        else repo.search_claims(vector, limit=diagnostic_k)
    )
    candidates = [
        {
            "rank": rank,
            "episode_id": hit.episode_id,
            "similarity": round(hit.similarity, 6),
        }
        for rank, hit in enumerate(hits, start=1)
    ]
    expected = [int(value) for value in probe.get("expected_episode_ids", [])]
    expected_hits: dict[str, dict[str, Any] | None] = {}
    for episode_id in expected:
        expected_hits[str(episode_id)] = next(
            (candidate for candidate in candidates if candidate["episode_id"] == episode_id), None
        )
    return {
        "id": probe["id"],
        "check": probe["check"],
        "mode": probe["mode"],
        "expected_episode_ids": expected,
        "expected_hits": expected_hits,
        "candidates": candidates,
    }


def analyze(results: Sequence[dict[str, Any]], *, current_top_k: int = 5) -> dict[str, Any]:
    c1_positive = [r for r in results if r["check"] == "C1" and r["mode"] == "positive"]
    c1_negative = [r for r in results if r["check"] == "C1" and r["mode"] == "negative"]
    c2_positive = [r for r in results if r["check"] == "C2" and r["mode"] == "positive"]

    def expected_candidates(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            hit
            for row in rows
            for hit in row["expected_hits"].values()
            if hit is not None
        ]

    all_expected_present = all(
        hit is not None
        for row in c1_positive + c2_positive
        for hit in row["expected_hits"].values()
    )
    c1_expected = expected_candidates(c1_positive)
    c2_expected = expected_candidates(c2_positive)
    c1_upper = min((hit["similarity"] for hit in c1_expected), default=None)
    c1_negative_max = max(
        (
            row["candidates"][0]["similarity"]
            for row in c1_negative
            if row["candidates"]
        ),
        default=None,
    )
    c1_safe = (
        c1_upper is not None
        and c1_negative_max is not None
        and c1_negative_max < c1_upper
    )
    c1_recommended = (
        _floor_hundredth((c1_upper + c1_negative_max) / 2) if c1_safe else None
    )

    c2_upper = min((hit["similarity"] for hit in c2_expected), default=None)
    c2_recommended = _floor_hundredth(c2_upper) if c2_upper is not None else None
    expected_ranks = [hit["rank"] for hit in c1_expected + c2_expected]
    required_top_k = max(expected_ranks, default=current_top_k)

    return {
        "all_expected_sources_retrieved": all_expected_present,
        "required_top_k": required_top_k,
        "current_top_k_sufficient": required_top_k <= current_top_k,
        "c1": {
            "negative_max_exclusive": c1_negative_max,
            "positive_min_inclusive": c1_upper,
            "safe_band_exists": c1_safe,
            "recommended_threshold": c1_recommended,
        },
        "c2": {
            "positive_min_inclusive": c2_upper,
            "recommended_threshold": c2_recommended,
        },
        "calibration_passed": bool(
            all_expected_present
            and c1_safe
            and c1_recommended is not None
            and c2_recommended is not None
        ),
    }


def calibrate(database_url: str, spec_path: Path, region: str, diagnostic_k: int) -> dict[str, Any]:
    config = Config.from_env()
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    embedder = BedrockEmbedder(
        model_id=config.embed_model_id,
        dim=config.embed_dim,
        batch_size=config.embed_batch_size,
        region=region,
        max_attempts=config.max_retry_attempts,
        base_delay=config.retry_base_delay_s,
        max_delay=config.retry_max_delay_s,
    )
    conn = connect(database_url)
    try:
        repo = CockroachRepository(conn)
        stats = repo.corpus_stats()
        results = [
            run_probe(probe, repo, embedder, diagnostic_k=diagnostic_k)
            for probe in spec["probes"]
        ]
    finally:
        conn.close()
    return {
        "model": config.embed_model_id,
        "dimension": config.embed_dim,
        "diagnostic_k": diagnostic_k,
        "corpus": stats,
        "analysis": analyze(results, current_top_k=config.c2_top_k),
        "probes": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--spec", type=Path, default=DEFAULT_SPEC)
    parser.add_argument("--region", default=os.environ.get("AWS_REGION", "us-west-2"))
    parser.add_argument("--diagnostic-k", type=int, default=10)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if not args.database_url:
        print("error: --database-url or DATABASE_URL is required", file=sys.stderr)
        return 2
    if args.diagnostic_k < 5:
        print("error: --diagnostic-k must be at least 5", file=sys.stderr)
        return 2

    payload = calibrate(args.database_url, args.spec, args.region, args.diagnostic_k)
    rendered = json.dumps(payload, indent=2)
    print(rendered)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8")
    return 0 if payload["analysis"]["calibration_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
