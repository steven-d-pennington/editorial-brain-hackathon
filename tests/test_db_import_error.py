"""Database driver failures retain the loader cause without exposing the DSN."""

from __future__ import annotations

import builtins
import base64
import hashlib
import re

import pytest

from editorial_brain import db


def test_connect_preserves_psycopg_import_cause_but_not_dsn(monkeypatch):
    original_import = builtins.__import__

    def reject_psycopg(name, *args, **kwargs):
        if name == "psycopg":
            raise ImportError("safe-loader-detail")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", reject_psycopg)

    with pytest.raises(db.DatabaseError) as captured:
        db.connect("postgresql://user:secret-value@private.example/database")

    message = str(captured.value)
    assert "safe-loader-detail" in message
    assert "secret-value" not in message
    assert "private.example" not in message


def test_verifying_url_without_root_cert_uses_packaged_cockroach_cloud_roots():
    assert db._root_cert_options(
        "postgresql://user:password@db.example/database?sslmode=verify-full"
    ) == {"sslrootcert": str(db.COCKROACH_CLOUD_CA_BUNDLE)}


def test_packaged_cockroach_cloud_roots_are_the_expected_public_trust_anchors():
    pem = db.COCKROACH_CLOUD_CA_BUNDLE.read_text(encoding="ascii")
    blocks = re.findall(
        r"-----BEGIN CERTIFICATE-----(.*?)-----END CERTIFICATE-----", pem, re.DOTALL
    )
    fingerprints = {
        hashlib.sha256(base64.b64decode(re.sub(r"\s", "", block))).hexdigest().upper()
        for block in blocks
    }
    assert fingerprints == {
        "96BCEC06264976F37460779ACF28C5A7CFE8A3C0AAE11A8FFCEE05C0BDDF08C6",
        "69729B8E15A86EFC177A57AFB7171DFC64ADD28C2FCA8CF1507E34453CCB1470",
    }


@pytest.mark.parametrize(
    "dsn",
    (
        "postgresql://db.example/database?sslmode=require",
        "postgresql://db.example/database?sslmode=verify-full&sslrootcert=/custom/root.crt",
        "postgresql://db.example/database",
    ),
)
def test_runtime_does_not_override_nonverifying_or_explicit_certificate_settings(dsn):
    assert db._root_cert_options(dsn) == {}
