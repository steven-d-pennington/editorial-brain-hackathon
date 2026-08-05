"""Build the static public demo without mutating the checked-in UI source."""

from __future__ import annotations

import argparse
from html import escape
from pathlib import Path
import re
import shutil
from urllib.parse import urlsplit


ASSETS = ("index.html", "app.js", "styles.css")
API_META = re.compile(
    r'(<meta\s+id="api-base"\s+name="editorial-api-base"\s+content=")[^"]*(">)'
)
PRODUCER_API_META = re.compile(
    r'(<meta\s+id="producer-api-base"\s+name="editorial-producer-api-base"\s+content=")[^"]*(">)'
)
COGNITO_DOMAIN_META = re.compile(
    r'(<meta\s+id="cognito-domain"\s+name="editorial-cognito-domain"\s+content=")[^"]*(">)'
)
COGNITO_CLIENT_META = re.compile(
    r'(<meta\s+id="cognito-client-id"\s+name="editorial-cognito-client-id"\s+content=")[^"]*(">)'
)


def validated_api_base(value: str) -> str:
    """Return a canonical HTTPS origin and reject credential-like or path-bearing input."""
    parsed = urlsplit(value.strip())
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("public API base must be an absolute HTTPS URL")
    if parsed.username or parsed.password:
        raise ValueError("public API base must not contain credentials")
    if parsed.query or parsed.fragment or parsed.path not in ("", "/"):
        raise ValueError("public API base must be an origin without a path, query, or fragment")
    if parsed.port not in (None, 443):
        raise ValueError("public API base must use the default HTTPS port")
    return value.strip().rstrip("/")


def validated_cognito_domain(value: str) -> str:
    origin = validated_api_base(value)
    hostname = urlsplit(origin).hostname or ""
    if not hostname.endswith(".amazoncognito.com") or ".auth." not in hostname:
        raise ValueError("Cognito domain must be an AWS hosted-UI origin")
    return origin


def validated_client_id(value: str) -> str:
    candidate = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9]{10,128}", candidate):
        raise ValueError("Cognito client ID has an unexpected format")
    return candidate


def build_ui(
    source: Path,
    destination: Path,
    api_base: str,
    *,
    producer_api_base: str = "",
    cognito_domain: str = "",
    cognito_client_id: str = "",
) -> None:
    api_origin = validated_api_base(api_base)
    producer_values = (producer_api_base, cognito_domain, cognito_client_id)
    if any(producer_values) and not all(producer_values):
        raise ValueError("producer API, Cognito domain, and Cognito client ID must be supplied together")
    producer_origin = validated_api_base(producer_api_base) if producer_api_base else ""
    auth_origin = validated_cognito_domain(cognito_domain) if cognito_domain else ""
    client_id = validated_client_id(cognito_client_id) if cognito_client_id else ""
    missing = [name for name in ASSETS if not (source / name).is_file()]
    if missing:
        raise FileNotFoundError(f"missing UI assets: {', '.join(missing)}")

    shutil.rmtree(destination, ignore_errors=True)
    destination.mkdir(parents=True)
    for name in ASSETS:
        shutil.copy2(source / name, destination / name)

    index_path = destination / "index.html"
    html = index_path.read_text(encoding="utf-8")
    rendered, replacements = API_META.subn(
        rf"\g<1>{escape(api_origin, quote=True)}\g<2>", html
    )
    if replacements != 1:
        raise RuntimeError("expected exactly one editorial-api-base meta element")
    for pattern, value, label in (
        (PRODUCER_API_META, producer_origin, "editorial-producer-api-base"),
        (COGNITO_DOMAIN_META, auth_origin, "editorial-cognito-domain"),
        (COGNITO_CLIENT_META, client_id, "editorial-cognito-client-id"),
    ):
        rendered, replacements = pattern.subn(
            rf"\g<1>{escape(value, quote=True)}\g<2>", rendered
        )
        if replacements != 1:
            raise RuntimeError(f"expected exactly one {label} meta element")
    index_path.write_text(rendered, encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("ui"))
    parser.add_argument("--output", type=Path, default=Path("build/public-ui"))
    parser.add_argument("--api-base", required=True)
    parser.add_argument("--producer-api-base", default="")
    parser.add_argument("--cognito-domain", default="")
    parser.add_argument("--cognito-client-id", default="")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    build_ui(
        args.source,
        args.output,
        args.api_base,
        producer_api_base=args.producer_api_base,
        cognito_domain=args.cognito_domain,
        cognito_client_id=args.cognito_client_id,
    )
    print(f"Built {len(ASSETS)} public UI assets with an HTTPS API origin.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
