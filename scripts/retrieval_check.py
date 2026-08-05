#!/usr/bin/env python3
"""S0-13 — vector retrieval quality harness.

This is the sprint's exit gate and the evidence that finalizes ADR-002. It asks the only question
that matters for check C1: **given a passage phrased the way a new draft would phrase it, does
nearest-neighbour search surface the prior episode that covers the same ground?**

The queries in sample-corpus/retrieval-queries.json are deliberately paraphrased rather than quoted
from the corpus. A harness that quotes the corpus back at itself will report excellent numbers and
predict nothing about real performance.

    python scripts/retrieval_check.py --database-url 'postgresql://...'

Exit code 0 if the acceptance thresholds in ADR-002 are met, 1 if not — so it can gate CI later.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from editorial_brain.config import Config  # noqa: E402
from editorial_brain.db import CockroachRepository, connect  # noqa: E402
from editorial_brain.embeddings import BedrockEmbedder  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_QUERIES = REPO_ROOT / "sample-corpus" / "retrieval-queries.json"

# Acceptance thresholds — docs/EVALUATION.md. Keep this source and the public evaluation summary
# synchronized when changing them.
MIN_HIT_AT_1 = 0.5
MIN_HIT_AT_5 = 0.8


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--queries", type=Path, default=DEFAULT_QUERIES)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--region", default=os.environ.get("AWS_REGION"))
    parser.add_argument("--json", action="store_true", help="Emit machine-readable results")
    args = parser.parse_args()

    if not args.database_url:
        print("error: --database-url or DATABASE_URL is required", file=sys.stderr)
        return 2

    config = Config.from_env()
    spec = json.loads(args.queries.read_text(encoding="utf-8"))
    queries = spec["queries"]

    embedder = BedrockEmbedder(
        model_id=config.embed_model_id,
        dim=config.embed_dim,
        batch_size=config.embed_batch_size,
        region=args.region,
    )

    conn = connect(args.database_url)
    try:
        repo = CockroachRepository(conn)
        stats = repo.corpus_stats()
        if stats["segments"] == 0:
            print("error: corpus is empty — run `make ingest-sample` first", file=sys.stderr)
            return 2

        results = [_run_one(q, repo, embedder, args.k) for q in queries]
    finally:
        conn.close()

    return _report(results, stats, config, args)


def _run_one(query: dict, repo: CockroachRepository, embedder: BedrockEmbedder, k: int) -> dict:
    vector = embedder.embed_query(query["query"])
    hits = repo.search_segments(vector, limit=k)
    expected = query["expect_episode_id"]

    rank = next((i + 1 for i, h in enumerate(hits) if h.episode_id == expected), None)
    return {
        "id": query["id"],
        "query": query["query"],
        "expected_episode": expected,
        "planted_continuity": bool(query.get("planted_continuity")),
        "rank": rank,
        "top_episode": hits[0].episode_id if hits else None,
        "top_similarity": round(hits[0].similarity, 4) if hits else None,
        "hit_at_1": rank == 1,
        "hit_at_k": rank is not None,
        # Reciprocal rank: 1.0 for a top hit, 0.2 for fifth, 0 for a miss. Averaged into MRR, this
        # distinguishes "barely retrieved" from "retrieved first", which raw hit-rate cannot.
        "reciprocal_rank": round(1.0 / rank, 4) if rank else 0.0,
    }


def _report(results: list[dict], stats: dict, config: Config, args) -> int:
    n = len(results)
    hit1 = sum(r["hit_at_1"] for r in results) / n
    hitk = sum(r["hit_at_k"] for r in results) / n
    mrr = sum(r["reciprocal_rank"] for r in results) / n

    planted = [r for r in results if r["planted_continuity"]]
    planted_ok = all(r["hit_at_k"] for r in planted)

    passed = hit1 >= MIN_HIT_AT_1 and hitk >= MIN_HIT_AT_5 and planted_ok

    if args.json:
        print(json.dumps(
            {
                "model": config.embed_model_id,
                "dim": config.embed_dim,
                "k": args.k,
                "corpus": stats,
                "hit_at_1": round(hit1, 4),
                f"hit_at_{args.k}": round(hitk, 4),
                "mrr": round(mrr, 4),
                "planted_continuity_all_retrieved": planted_ok,
                "passed": passed,
                "queries": results,
            },
            indent=2,
        ))
        return 0 if passed else 1

    print(f"\nRetrieval quality — {config.embed_model_id} ({config.embed_dim}d), k={args.k}")
    print(f"Corpus: {stats['episodes']} episodes / {stats['segments']} segments\n")
    print(f"{'id':<5} {'exp':<6} {'rank':<5} {'top':<6} {'sim':<8} query")
    print("-" * 92)
    for r in results:
        rank = str(r["rank"]) if r["rank"] else "MISS"
        flag = "*" if r["planted_continuity"] else " "
        sim = f"{r['top_similarity']:.4f}" if r["top_similarity"] is not None else "-"
        print(f"{r['id']:<5} {r['expected_episode']:<6} {rank:<5} {str(r['top_episode']):<6} {sim:<8} {flag}{r['query'][:52]}")

    print("-" * 92)
    print(f"  hit@1        {hit1:.2f}   (threshold {MIN_HIT_AT_1})")
    print(f"  hit@{args.k}        {hitk:.2f}   (threshold {MIN_HIT_AT_5})")
    print(f"  MRR          {mrr:.3f}")
    print(f"  planted continuity queries all retrieved: {planted_ok}")
    print(f"\n  {'PASS' if passed else 'FAIL'} — record these numbers in docs/EVALUATION.md")
    if not passed:
        print("  Check chunking and corpus quality before switching embedding models.")
    print("  (* = planted continuity query; a miss here breaks the demo)\n")

    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
