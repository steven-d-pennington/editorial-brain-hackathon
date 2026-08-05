from __future__ import annotations

from pathlib import Path
from http.server import ThreadingHTTPServer
import json
import sys
import threading
from types import SimpleNamespace
import urllib.error
import urllib.parse
import urllib.request

import pytest

import scripts.local_credential_vault as vault

from scripts.local_credential_vault import (
    _validate_passwords,
    build_connection_url,
    load_vault,
    make_handler,
    save_vault,
)


windows_only = pytest.mark.skipif(__import__("os").name != "nt", reason="Windows DPAPI only")


def test_build_connection_url_targets_editorial_database_and_escapes_credentials() -> None:
    result = build_connection_url(
        "postgresql://host.example:26257/defaultdb?sslmode=verify-full",
        "editorial_app",
        "a password!with@symbols",
    )
    parsed = urllib.parse.urlsplit(result)
    assert parsed.username == "editorial_app"
    assert urllib.parse.unquote(parsed.password or "") == "a password!with@symbols"
    assert parsed.path == "/editorial_brain"
    assert parsed.query == "sslmode=verify-full"


@windows_only
def test_dpapi_vault_round_trip_does_not_write_plaintext(tmp_path: Path) -> None:
    path = tmp_path / "credentials.dpapi"
    payload = {
        "version": 1,
        "base_url": "postgresql://host.example:26257/editorial_brain",
        "profiles": {
            "admin": {"username": "editorial_admin", "password": "admin-secret-value"},
            "app": {"username": "editorial_app", "password": "app-secret-value"},
        },
    }
    save_vault(payload, path)
    encoded = path.read_bytes()
    assert b"admin-secret-value" not in encoded
    assert b"app-secret-value" not in encoded
    assert b"postgresql://" not in encoded
    assert load_vault(path) == payload


def test_password_validation_requires_matching_confirmations() -> None:
    valid = {
        "admin_password": ["admin-value"],
        "admin_confirm": ["admin-value"],
        "app_password": ["app-value"],
        "app_confirm": ["app-value"],
    }
    assert _validate_passwords(valid) == ("admin-value", "app-value")

    mismatched = {**valid, "app_confirm": ["different"]}
    with pytest.raises(ValueError, match="do not match"):
        _validate_passwords(mismatched)

    reused = {**valid, "app_password": ["admin-value"], "app_confirm": ["admin-value"]}
    assert _validate_passwords(reused) == ("admin-value", "admin-value")


def test_loopback_form_has_security_headers_and_requires_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "test-token"
    vault_path = tmp_path / "credentials.dpapi"
    saved: dict[str, object] = {}

    def fake_save(payload: dict[str, object], path: Path) -> Path:
        saved.update(payload)
        return path

    monkeypatch.setattr(vault, "save_vault", fake_save)
    handler = make_handler(
        token=token,
        base_url="postgresql://host.example:26257/editorial_brain?sslmode=verify-full",
        vault_path=vault_path,
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    root = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(f"{root}/?token={token}") as response:
            assert response.headers["Cache-Control"] == "no-store, max-age=0"
            assert response.headers["X-Frame-Options"] == "DENY"
            body = response.read()
            assert b'name="token" value="test-token"' in body
            assert b"{test-token}" not in body

        proxied = urllib.request.Request(
            f"{root}/?token={token}", headers={"Host": "device.example.ts.net"}
        )
        with urllib.request.urlopen(proxied) as response:
            assert response.status == 200

        invalid = urllib.request.Request(
            f"{root}/save",
            data=urllib.parse.urlencode({"token": "wrong"}).encode(),
            headers={"Origin": root},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(invalid)
        assert error.value.code == 403

        valid_fields = {
            "token": token,
            "admin_password": "admin-value",
            "admin_confirm": "admin-value",
            "app_password": "app-value",
            "app_confirm": "app-value",
        }
        valid_from_proxied_origin = urllib.request.Request(
            f"{root}/save",
            data=urllib.parse.urlencode(valid_fields).encode(),
            headers={"Origin": "https://evil.example"},
            method="POST",
        )
        with urllib.request.urlopen(valid_from_proxied_origin) as response:
            assert response.status == 200
        thread.join(timeout=2)
        assert not thread.is_alive()
        profiles = saved["profiles"]
        assert isinstance(profiles, dict)
        assert profiles["app"]["password"] == "app-value"
    finally:
        server.shutdown()
        server.server_close()


def test_sync_aws_secret_uses_stack_output_without_printing_value(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: dict[str, object] = {}

    class FakeCloudFormation:
        def describe_stacks(self, **kwargs: object) -> dict[str, object]:
            calls["describe"] = kwargs
            return {
                "Stacks": [
                    {"Outputs": [{"OutputKey": "DbSecretArn", "OutputValue": "secret-id"}]}
                ]
            }

    class FakeSecretsManager:
        def put_secret_value(self, **kwargs: object) -> dict[str, object]:
            calls["put"] = kwargs
            return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    class FakeSession:
        def client(self, name: str) -> object:
            return FakeCloudFormation() if name == "cloudformation" else FakeSecretsManager()

    def make_session(**kwargs: object) -> FakeSession:
        calls["session"] = kwargs
        return FakeSession()

    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(Session=make_session))
    monkeypatch.setattr(
        vault,
        "connection_for",
        lambda profile: ("postgresql://editorial_app:test-secret@db.example/editorial_brain", "test-secret"),
    )

    assert vault.sync_aws_secret("editorial-brain", "us-west-2", "editorial-brain-data-plane") == 0
    assert calls["session"] == {"profile_name": "editorial-brain", "region_name": "us-west-2"}
    assert calls["describe"] == {"StackName": "editorial-brain-data-plane"}
    put = calls["put"]
    assert isinstance(put, dict)
    assert put["SecretId"] == "secret-id"
    assert json.loads(str(put["SecretString"]))["DATABASE_URL"].startswith("postgresql://editorial_app:")
    assert "test-secret" not in capsys.readouterr().out


def test_admin_rotation_keeps_generated_password_out_of_arguments_and_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault_path = tmp_path / "credentials.dpapi"
    original = {
        "version": 1,
        "database": "editorial_brain",
        "base_url": "postgresql://db.example:26257/editorial_brain?sslmode=verify-full",
        "profiles": {
            "admin": {"username": "editorial_admin", "password": "shared-value"},
            "app": {"username": "editorial_app", "password": "shared-value"},
        },
    }
    saved: dict[str, object] = {}
    runs: list[dict[str, object]] = []

    monkeypatch.setattr(vault, "load_vault", lambda path=None: original)
    monkeypatch.setattr(
        vault,
        "connection_for",
        lambda profile, path=None: (
            f"postgresql://{profile}:shared-value@db.example:26257/editorial_brain?sslmode=verify-full",
            "shared-value",
        ),
    )
    monkeypatch.setattr(vault, "save_vault", lambda payload, path=None: saved.update(payload) or path)
    monkeypatch.setattr(vault, "_find_cockroach_sql", lambda: "cockroach-sql")
    monkeypatch.setattr(vault.os, "replace", lambda source, destination: None)

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        runs.append({"command": command, **kwargs})
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(vault.subprocess, "run", fake_run)

    assert vault.rotate_admin_password(vault_path) == 0
    profiles = saved["profiles"]
    assert isinstance(profiles, dict)
    generated = profiles["admin"]["password"]
    assert generated != "shared-value"
    assert profiles["app"]["password"] == "shared-value"
    assert all(str(generated) not in " ".join(run["command"]) for run in runs)
    assert str(generated) not in capsys.readouterr().out


def test_report_reader_provisioning_applies_and_verifies_only_read_grants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault_path = tmp_path / "credentials.dpapi"
    original = {
        "version": 1,
        "database": "editorial_brain",
        "base_url": "postgresql://db.example:26257/editorial_brain?sslmode=verify-full",
        "profiles": {
            "admin": {"username": "editorial_admin", "password": "admin-value"},
            "app": {"username": "editorial_app", "password": "app-value"},
        },
    }
    saved: dict[str, object] = {}
    runs: list[dict[str, object]] = []

    monkeypatch.setattr(vault, "load_vault", lambda path=None: original)
    monkeypatch.setattr(
        vault,
        "connection_for",
        lambda profile, path=None: (
            f"postgresql://{profile}:admin-value@db.example:26257/editorial_brain?sslmode=verify-full",
            "admin-value",
        ),
    )
    monkeypatch.setattr(vault, "save_vault", lambda payload, path=None: saved.update(payload) or path)
    monkeypatch.setattr(vault, "_find_cockroach_sql", lambda: "cockroach-sql")
    monkeypatch.setattr(vault.os, "replace", lambda source, destination: None)

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        runs.append({"command": command, **kwargs})
        if "--execute" in command:
            return SimpleNamespace(returncode=0, stdout="checks\n" + ",".join(["t"] * 13) + "\n")
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr(vault.subprocess, "run", fake_run)

    assert vault.provision_report_reader(vault_path) == 0
    profiles = saved["profiles"]
    assert isinstance(profiles, dict)
    generated = profiles["report"]["password"]
    grant_sql = str(runs[0]["input"])
    assert "GRANT SELECT ON TABLE public.review_runs, public.agent_audit_log" in grant_sql
    assert "GRANT CONNECT ON DATABASE editorial_brain" in grant_sql
    assert "GRANT USAGE ON SCHEMA public" in grant_sql
    assert "GRANT INSERT" not in grant_sql
    assert all(str(generated) not in " ".join(run["command"]) for run in runs)
    assert str(generated) not in capsys.readouterr().out


def test_sync_report_secret_uses_only_report_profile_and_stage_d_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: dict[str, object] = {}

    class FakeCloudFormation:
        def describe_stacks(self, **kwargs: object) -> dict[str, object]:
            return {
                "Stacks": [
                    {"Outputs": [{"OutputKey": "ReportDbSecretArn", "OutputValue": "report-secret-id"}]}
                ]
            }

    class FakeSecretsManager:
        def put_secret_value(self, **kwargs: object) -> dict[str, object]:
            calls["put"] = kwargs
            return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    class FakeSession:
        def client(self, name: str) -> object:
            return FakeCloudFormation() if name == "cloudformation" else FakeSecretsManager()

    monkeypatch.setitem(
        sys.modules, "boto3", SimpleNamespace(Session=lambda **kwargs: FakeSession())
    )
    monkeypatch.setattr(
        vault,
        "connection_for",
        lambda profile: (
            "postgresql://editorial_report:report-value@db.example/editorial_brain",
            "report-value",
        ),
    )

    assert vault.sync_aws_secret(
        "editorial-brain",
        "us-west-2",
        "editorial-brain-public-demo",
        vault_profile="report",
        output_key="ReportDbSecretArn",
    ) == 0
    put = calls["put"]
    assert isinstance(put, dict)
    assert put["SecretId"] == "report-secret-id"
    assert "editorial_report" in json.loads(str(put["SecretString"]))["DATABASE_URL"]
    assert "report-value" not in capsys.readouterr().out


def test_threshold_calibration_keeps_database_url_out_of_argv_and_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs: list[dict[str, object]] = []
    secret_url = "postgresql://editorial_app:secret-value@db.example/editorial_brain"
    monkeypatch.setattr(vault, "connection_for", lambda profile: (secret_url, "secret-value"))

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        runs.append({"command": command, **kwargs})
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(vault.subprocess, "run", fake_run)
    assert vault.run_threshold_calibration(
        "app", "editorial-brain", "us-west-2", "build/result.json"
    ) == 0
    call = runs[0]
    assert secret_url not in " ".join(call["command"])
    assert call["env"]["DATABASE_URL"] == secret_url
    assert "secret-value" not in capsys.readouterr().out


def test_synthetic_ingest_keeps_database_url_out_of_argv_and_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs: list[dict[str, object]] = []
    secret_url = "postgresql://editorial_app:secret-value@db.example/editorial_brain"
    monkeypatch.setattr(vault, "connection_for", lambda profile: (secret_url, "secret-value"))

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        runs.append({"command": command, **kwargs})
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(vault.subprocess, "run", fake_run)
    assert vault.ingest_synthetic_corpus(
        "app", "editorial-brain", "us-west-2", episode_id=1007
    ) == 0
    call = runs[0]
    assert secret_url not in " ".join(call["command"])
    assert call["env"]["DATABASE_URL"] == secret_url
    assert call["command"][2].endswith("1007.md")
    assert "secret-value" not in capsys.readouterr().out


def test_retrieval_check_keeps_database_url_out_of_argv_and_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs: list[dict[str, object]] = []
    secret_url = "postgresql://editorial_app:secret-value@db.example/editorial_brain"
    monkeypatch.setattr(vault, "connection_for", lambda profile: (secret_url, "secret-value"))

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        runs.append({"command": command, **kwargs})
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(vault.subprocess, "run", fake_run)
    assert vault.run_retrieval_check("app", "editorial-brain", "us-west-2") == 0
    call = runs[0]
    assert secret_url not in " ".join(call["command"])
    assert call["env"]["DATABASE_URL"] == secret_url
    assert call["env"]["AWS_PROFILE"] == "editorial-brain"
    assert call["env"]["AWS_REGION"] == "us-west-2"
    assert "secret-value" not in capsys.readouterr().out
