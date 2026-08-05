"""Public UI build tests; the checked-in local UI remains unchanged."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.build_public_ui import (
    ASSETS,
    build_ui,
    validated_api_base,
    validated_client_id,
    validated_cognito_domain,
)


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "value",
    (
        "http://api.example",
        "https://user:password@api.example",
        "https://api.example/v1",
        "https://api.example?token=value",
        "https://api.example#fragment",
        "https://api.example:8443",
        "not-a-url",
    ),
)
def test_public_api_base_rejects_unsafe_or_non_origin_values(value):
    with pytest.raises(ValueError):
        validated_api_base(value)


def test_public_api_base_normalizes_only_a_trailing_slash():
    assert validated_api_base("https://example.lambda-url.us-west-2.on.aws/") == (
        "https://example.lambda-url.us-west-2.on.aws"
    )


def test_build_copies_only_allowlisted_assets_and_injects_api_origin(tmp_path):
    source = ROOT / "ui"
    source_index = (source / "index.html").read_text(encoding="utf-8")
    destination = tmp_path / "public-ui"

    build_ui(source, destination, "https://example.lambda-url.us-west-2.on.aws/")

    assert {path.name for path in destination.iterdir()} == set(ASSETS)
    rendered = (destination / "index.html").read_text(encoding="utf-8")
    assert 'content="https://example.lambda-url.us-west-2.on.aws"' in rendered
    assert (source / "index.html").read_text(encoding="utf-8") == source_index


def test_build_injects_stage_e_configuration_only_as_an_all_or_none_group(tmp_path):
    destination = tmp_path / "public-ui"
    build_ui(
        ROOT / "ui",
        destination,
        "https://report.lambda-url.us-west-2.on.aws",
        producer_api_base="https://example.execute-api.us-west-2.amazonaws.com",
        cognito_domain="https://editorial.auth.us-west-2.amazoncognito.com",
        cognito_client_id="abc123def456",
    )
    rendered = (destination / "index.html").read_text(encoding="utf-8")
    assert "example.execute-api.us-west-2.amazonaws.com" in rendered
    assert "editorial.auth.us-west-2.amazoncognito.com" in rendered
    assert "abc123def456" in rendered

    with pytest.raises(ValueError, match="supplied together"):
        build_ui(
            ROOT / "ui",
            destination,
            "https://report.lambda-url.us-west-2.on.aws",
            producer_api_base="https://example.execute-api.us-west-2.amazonaws.com",
        )


def test_cognito_build_values_reject_non_aws_domains_and_malformed_clients():
    assert validated_cognito_domain(
        "https://editorial.auth.us-west-2.amazoncognito.com/"
    ) == "https://editorial.auth.us-west-2.amazoncognito.com"
    assert validated_client_id("abc123def456") == "abc123def456"
    with pytest.raises(ValueError):
        validated_cognito_domain("https://login.example.com")
    with pytest.raises(ValueError):
        validated_client_id("short")
