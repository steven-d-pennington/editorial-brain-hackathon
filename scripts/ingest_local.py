#!/usr/bin/env python3
"""Ingest local script files straight into CockroachDB, bypassing S3 and Lambda.

This is how a judge reproduces the corpus without deploying anything, and how the owner iterates on
chunking parameters without a redeploy cycle. It runs the *same* ingest code path as the Lambda —
only the source of the bytes differs — so a result here is evidence about the real pipeline.

    python scripts/ingest_local.py sample-corpus/episodes --database-url 'postgresql://...'
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from editorial_brain.config import Config  # noqa: E402
from editorial_brain.db import CockroachRepository, connect  # noqa: E402
from editorial_brain.embeddings import BedrockEmbedder  # noqa: E402
from editorial_brain.ingest import ingest_many  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", help="Directory of .md scripts, or a single script file")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--region", default=os.environ.get("AWS_REGION"))
    parser.add_argument("--model", default=None, help="Override BEDROCK_EMBED_MODEL_ID")
    parser.add_argument("--dry-run", action="store_true", help="Parse and chunk only; no Bedrock, no DB")
    parser.add_argument(
        "--no-claims",
        action="store_true",
        help="Skip the FR4 claim-extraction pass (cheaper; disables check C2 for these episodes)",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s %(message)s",
    )

    if args.model:
        os.environ["BEDROCK_EMBED_MODEL_ID"] = args.model
    config = Config.from_env()

    target = Path(args.path)
    if target.is_dir():
        files = sorted(p for p in target.glob("*.md") if not p.name.startswith("_"))
    else:
        files = [target]

    if not files:
        print(f"No .md scripts found in {target}", file=sys.stderr)
        return 1

    scripts = [(f"scripts/local/{p.name}", p.read_text(encoding="utf-8")) for p in files]

    if args.dry_run:
        return _dry_run(scripts, config)

    if not args.database_url:
        print("error: --database-url or DATABASE_URL is required (or use --dry-run)", file=sys.stderr)
        return 2

    embedder = BedrockEmbedder(
        model_id=config.embed_model_id,
        dim=config.embed_dim,
        batch_size=config.embed_batch_size,
        region=args.region,
    )

    conn = connect(args.database_url)
    try:
        repo = CockroachRepository(conn)

        # Claim extraction (FR4) is what makes check C2 possible; skipping it leaves episodic memory
        # intact and semantic memory empty, so C1 still works and C2 finds nothing.
        extractor = None
        if config.extract_claims and not args.no_claims:
            from editorial_brain.review.assembly import build_claim_extractor
            from editorial_brain.review.runner import AuditSink

            extractor = build_claim_extractor(config, audit=AuditSink(repo, actor="ingest"))

        results, failures = ingest_many(
            scripts, embedder=embedder, repo=repo, config=config, claim_extractor=extractor
        )
        conn.commit()
        stats = repo.corpus_stats()
        total_claims = repo.count_claims()
    finally:
        conn.close()

    for r in results:
        verb = "replaced" if r.replaced_existing else "ingested"
        print(
            f"  {verb}: {r.episode_id} {r.title!r} — {r.turns} turns, "
            f"{r.segments_written} segments, {r.claims_written} claims"
        )
    for f in failures:
        print(f"  FAILED: {f['script_key']} — {f['error']}", file=sys.stderr)

    print(
        f"\nCorpus now holds {stats['episodes']} episodes / {stats['segments']} segments "
        f"/ {total_claims} claims."
    )
    return 1 if failures else 0


def _dry_run(scripts: list[tuple[str, str]], config: Config) -> int:
    """Parse and chunk without touching Bedrock or the database.

    Useful for tuning CHUNK_MAX_TOKENS before spending money on embeddings.
    """
    from editorial_brain.chunking import build_segments, estimate_tokens
    from editorial_brain.script_parser import parse_script

    total_segments = 0
    for key, text in scripts:
        parsed = parse_script(text, source_key=key)
        segments = build_segments(parsed, config.chunk_max_tokens, config.chunk_overlap_tokens)
        total_segments += len(segments)
        sizes = [estimate_tokens(s.content) for s in segments]
        print(
            f"  {parsed.meta.episode_id} {parsed.meta.title!r}: "
            f"{len(parsed.turns)} turns -> {len(segments)} segments "
            f"(tokens min={min(sizes)} max={max(sizes)} avg={sum(sizes) // len(sizes)})"
        )

    print(
        f"\nDRY RUN: {len(scripts)} scripts, {total_segments} segments. "
        f"chunk_max_tokens={config.chunk_max_tokens} overlap={config.chunk_overlap_tokens}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
