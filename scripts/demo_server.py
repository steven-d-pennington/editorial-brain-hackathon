#!/usr/bin/env python3
"""Serve the anonymous demo UI locally with synthetic fixture data; no cloud calls."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from editorial_brain.local_demo import create_server  # noqa: E402
from editorial_brain.producer_demo import ProducerDemoApi, create_campaign_workflow  # noqa: E402
from editorial_brain.report_api import FileReportSource  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="Local bind address")
    parser.add_argument("--port", type=int, default=4173, help="Local port")
    parser.add_argument(
        "--fixture",
        type=Path,
        default=REPO_ROOT / "sample-corpus" / "demo" / "stage-f-review-runs.json",
        help="Synthetic read-model fixture",
    )
    args = parser.parse_args()

    episode_paths = sorted((REPO_ROOT / "sample-corpus" / "episodes").glob("*.md"))
    workflow = create_campaign_workflow(
        repo_root=REPO_ROOT,
        manifest_path=REPO_ROOT / "sample-corpus" / "demo" / "stage-f-scenarios.json",
        report_fixture_path=args.fixture,
        episode_paths=episode_paths,
    )
    source = FileReportSource(args.fixture, visible_run_ids=workflow.visible_run_ids)
    server = create_server(
        source,
        host=args.host,
        port=args.port,
        ui_dir=REPO_ROOT / "ui",
        producer_api=ProducerDemoApi(workflow),
    )
    host, port = server.server_address[:2]
    print(f"Editorial Brain local demo: http://{host}:{port}")
    print("Synthetic fixture/replay only; no AWS, database, or model calls. Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
