#!/usr/bin/env python3
"""Run the review agent against a local draft (S1-09, S1-12).

Same code path as the Lambda — only the source of the draft bytes differs.

    python scripts/review_local.py sample-corpus/drafts/1010-draft.md --database-url '...'

Resumability demo (PRD §10, the middle third of the video):

    # stop hard, partway through
    python scripts/review_local.py <draft> --crash-after 12
    # run again with the same --ref: it adopts the interrupted run and continues
    python scripts/review_local.py <draft>

Because `episode_ref` defaults to the draft's filename, the second command needs no extra
arguments — resuming is what happens by default, which is the property worth demonstrating.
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
from editorial_brain.review.assembly import build_review_runner  # noqa: E402
from editorial_brain.review.report import render_json, render_markdown  # noqa: E402
from editorial_brain.review.runner import ReviewRunner  # noqa: E402


class _CrashingRunner(ReviewRunner):
    """Dies mid-run, to prove the run resumes. Demo/testing only."""

    def __init__(self, *args, crash_after: int, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._crash_after = crash_after
        self._units_seen = 0

    def _out_of_time(self) -> bool:
        self._units_seen += 1
        if self._units_seen > self._crash_after:
            raise RuntimeError(
                f"simulated crash after {self._crash_after} units — "
                "re-run the same command without --crash-after to resume"
            )
        return super()._out_of_time()


def _budget_for(max_units: int, margin_ms: int):
    """A fake Lambda clock that 'runs out' after N units, exercising the real park path."""
    seen = {"n": 0}

    def remaining_ms() -> float:
        seen["n"] += 1
        return 1e9 if seen["n"] <= max_units else float(margin_ms - 1)

    return remaining_ms


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("draft", help="Path to the draft script")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--ref", default=None, help="Resume key (default: draft filename)")
    parser.add_argument("--out", type=Path, default=None, help="Write the report here (.md and .json)")
    parser.add_argument("--json", action="store_true", help="Print JSON instead of markdown")
    parser.add_argument("--max-units", type=int, default=None, help="Park after N units (graceful)")
    parser.add_argument("--crash-after", type=int, default=None, help="Crash after N units (hard kill)")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s %(message)s",
    )

    if not args.database_url:
        print("error: --database-url or DATABASE_URL is required", file=sys.stderr)
        return 2

    draft_path = Path(args.draft)
    draft_text = draft_path.read_text(encoding="utf-8")
    episode_ref = args.ref or draft_path.stem

    config = Config.from_env()
    remaining_ms = _budget_for(args.max_units, config.time_budget_margin_ms) if args.max_units else None

    conn = connect(args.database_url)
    try:
        repo = CockroachRepository(conn)
        runner, _audit = build_review_runner(repo, config, remaining_ms=remaining_ms)

        if args.crash_after is not None:
            runner = _CrashingRunner(
                repo=repo,
                embedder=runner.embedder,
                config=config,
                checks=runner.checks,
                remaining_ms=remaining_ms,
                audit_sink=runner.audit_sink,
                crash_after=args.crash_after,
            )

        result = runner.run(draft_text, episode_ref, script_key=str(draft_path))
    finally:
        conn.close()

    rendered = (
        render_json(result, draft_title=episode_ref, script_key=str(draft_path))
        if args.json
        else render_markdown(result, draft_title=episode_ref, script_key=str(draft_path))
    )
    print(rendered)

    if args.out:
        args.out.with_suffix(".md").write_text(
            render_markdown(result, draft_title=episode_ref, script_key=str(draft_path)), encoding="utf-8"
        )
        args.out.with_suffix(".json").write_text(
            render_json(result, draft_title=episode_ref, script_key=str(draft_path)), encoding="utf-8"
        )
        print(f"\nWrote {args.out.with_suffix('.md')} and {args.out.with_suffix('.json')}", file=sys.stderr)

    if result.status != "complete":
        print(
            f"\nRun {result.run_id} is {result.status} — re-run to resume from the checkpoint.",
            file=sys.stderr,
        )
        return 3

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
