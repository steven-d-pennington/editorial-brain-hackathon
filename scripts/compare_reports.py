#!/usr/bin/env python3
"""Compare two review reports for equivalence (S1-12).

The resumability proof: a run killed partway and resumed must produce exactly the findings of an
uninterrupted run — none lost, none duplicated (FR10, PRD §12).

    python scripts/compare_reports.py baseline.json resumed.json

Compares the finding *set*, not the JSON: run ids, timestamps, and unit counts legitimately differ
between an interrupted run and a clean one. What must not differ is what the editor is told.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path


def finding_keys(path: Path) -> Counter:
    report = json.loads(path.read_text(encoding="utf-8"))
    # A Counter, not a set: duplication is the failure mode being tested, and a set would hide it.
    return Counter(
        (f["check"], f.get("rule_id"), f.get("draft_seq"), f["severity"], f["message"])
        for f in report["findings"]
    )


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2

    baseline_path, resumed_path = Path(sys.argv[1]), Path(sys.argv[2])
    baseline, resumed = finding_keys(baseline_path), finding_keys(resumed_path)

    print(f">> baseline={sum(baseline.values())} findings, resumed={sum(resumed.values())} findings")

    if baseline == resumed:
        print("   PASS — the resumed run produced identical findings (FR10)")
        return 0

    lost = baseline - resumed
    extra = resumed - baseline

    print(f"   FAIL — {sum(lost.values())} lost, {sum(extra.values())} duplicated or spurious")
    for label, group in (("LOST", lost), ("EXTRA", extra)):
        for (check, rule_id, seq, severity, message), count in group.items():
            suffix = f" x{count}" if count > 1 else ""
            print(f"     {label}{suffix}: [{check}] seq={seq} rule={rule_id} {severity} — {message[:90]}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
