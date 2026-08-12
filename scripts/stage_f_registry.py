"""Validate and consume the immutable Stage F scenario registry locally."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "sample-corpus" / "demo" / "stage-f-scenarios.json"
EXPECTED_IDS = {f"planted-review-{episode}" for episode in range(1011, 1023)}
S3_BUCKET_PATTERN = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")


def load_registry(manifest_path: str | Path = DEFAULT_MANIFEST) -> tuple[Path, ...]:
    manifest = Path(manifest_path).resolve()
    payload: dict[str, Any] = json.loads(manifest.read_text(encoding="utf-8"))
    entries = payload.get("scenarios")
    if not isinstance(entries, list) or len(entries) != len(EXPECTED_IDS):
        raise ValueError("Stage F registry must contain exactly 12 scenarios")

    ids = {str(entry.get("scenario_id", "")) for entry in entries if isinstance(entry, dict)}
    if ids != EXPECTED_IDS:
        raise ValueError("Stage F registry must contain the exact approved scenario IDs")

    paths: list[Path] = []
    for entry in entries:
        relative = Path(str(entry.get("draft_path", "")))
        source = (ROOT / relative).resolve()
        if ROOT not in source.parents or not source.is_file():
            raise ValueError("Stage F draft paths must resolve to repository files")
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        if digest != entry.get("sha256"):
            raise ValueError(f"Stage F digest mismatch for {relative.as_posix()}")
        paths.append(source)
    if len(set(paths)) != len(paths):
        raise ValueError("Stage F draft paths must be unique")
    return tuple(paths)


def package_registry(target_path: str | Path, manifest_path: str | Path = DEFAULT_MANIFEST) -> None:
    manifest = Path(manifest_path).resolve()
    sources = load_registry(manifest)
    target = Path(target_path)
    shutil.rmtree(target, ignore_errors=True)
    drafts = target / "drafts"
    drafts.mkdir(parents=True)
    shutil.copy2(manifest, target / "stage-f-scenarios.json")
    for source in sources:
        shutil.copy2(source, drafts / source.name)


def upload_registry(
    bucket: str,
    *,
    profile: str,
    region: str,
    manifest_path: str | Path = DEFAULT_MANIFEST,
) -> None:
    """Upload only integrity-checked registry drafts without shell parsing."""

    if not S3_BUCKET_PATTERN.fullmatch(bucket):
        raise ValueError("a valid S3 bucket name is required")
    if not profile or not region:
        raise ValueError("AWS profile and region are required")
    for source in load_registry(manifest_path):
        subprocess.run(
            [
                "aws",
                "--profile",
                profile,
                "--region",
                region,
                "s3",
                "cp",
                str(source),
                f"s3://{bucket}/drafts/SAMPLE/{source.name}",
                "--only-show-errors",
            ],
            check=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("verify", "paths", "package", "upload"))
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    parser.add_argument("--target")
    parser.add_argument("--bucket")
    parser.add_argument("--profile")
    parser.add_argument("--region")
    args = parser.parse_args()

    sources = load_registry(args.manifest)
    if args.command == "verify":
        print(">> exact 12-file Stage F registry and digests verified")
    elif args.command == "paths":
        for source in sources:
            print(source.relative_to(ROOT).as_posix())
    elif args.command == "package":
        if not args.target:
            parser.error("package requires --target")
        package_registry(args.target, args.manifest)
        print(f">> packaged exact Stage F registry in {args.target}")
    else:
        if not args.bucket or not args.profile or not args.region:
            parser.error("upload requires --bucket, --profile, and --region")
        upload_registry(
            args.bucket,
            profile=args.profile,
            region=args.region,
            manifest_path=args.manifest,
        )
        print(">> uploaded exactly 12 integrity-checked Stage F drafts")


if __name__ == "__main__":
    main()
