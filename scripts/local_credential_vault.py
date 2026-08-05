"""Local-only CockroachDB credential capture backed by Windows DPAPI.

The setup page binds only to 127.0.0.1 and writes an encrypted vault beneath
LOCALAPPDATA. Plaintext passwords are never written to disk or printed.
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from urllib.parse import parse_qs, quote, urlencode, urlsplit, urlunsplit
import webbrowser


DATABASE_NAME = "editorial_brain"
ADMIN_USER = "editorial_admin"
APP_USER = "editorial_app"
REPORT_USER = "editorial_report"
MAX_FORM_BYTES = 16 * 1024
VAULT_MAGIC = b"EBV1"


class DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def default_vault_path() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise RuntimeError("LOCALAPPDATA is required on Windows")
    return Path(local_app_data) / "EditorialBrain" / "cockroach-credentials.dpapi"


def _require_windows() -> None:
    if os.name != "nt":
        raise RuntimeError("This credential vault requires Windows DPAPI")


def _blob_from_bytes(value: bytes) -> tuple[DataBlob, ctypes.Array[ctypes.c_char]]:
    buffer = ctypes.create_string_buffer(value)
    blob = DataBlob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    return blob, buffer


def _dpapi_transform(value: bytes, *, protect: bool) -> bytes:
    _require_windows()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    input_blob, input_buffer = _blob_from_bytes(value)
    output_blob = DataBlob()

    if protect:
        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(DataBlob),
            wintypes.LPCWSTR,
            ctypes.POINTER(DataBlob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(DataBlob),
        ]
        crypt32.CryptProtectData.restype = wintypes.BOOL
        ok = crypt32.CryptProtectData(
            ctypes.byref(input_blob),
            "Editorial Brain local CockroachDB credentials",
            None,
            None,
            None,
            0x1,  # CRYPTPROTECT_UI_FORBIDDEN
            ctypes.byref(output_blob),
        )
    else:
        crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(DataBlob),
            ctypes.POINTER(wintypes.LPWSTR),
            ctypes.POINTER(DataBlob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(DataBlob),
        ]
        crypt32.CryptUnprotectData.restype = wintypes.BOOL
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(input_blob), None, None, None, None, 0x1, ctypes.byref(output_blob)
        )

    # Keep the ctypes buffer alive until the Windows call has consumed input_blob.
    del input_buffer
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(output_blob.pbData, ctypes.c_void_p))


def protect_bytes(value: bytes) -> bytes:
    return _dpapi_transform(value, protect=True)


def unprotect_bytes(value: bytes) -> bytes:
    return _dpapi_transform(value, protect=False)


def save_vault(payload: dict[str, object], path: Path | None = None) -> Path:
    destination = path or default_vault_path()
    destination.parent.mkdir(parents=True, exist_ok=True)
    plaintext = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ciphertext = VAULT_MAGIC + protect_bytes(plaintext)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile("wb", delete=False, dir=destination.parent) as handle:
            temp_name = handle.name
            handle.write(ciphertext)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, 0o600)
        os.replace(temp_name, destination)
        temp_name = None
        return destination
    finally:
        if temp_name:
            Path(temp_name).unlink(missing_ok=True)


def load_vault(path: Path | None = None) -> dict[str, object]:
    source = path or default_vault_path()
    encoded = source.read_bytes()
    if not encoded.startswith(VAULT_MAGIC):
        raise RuntimeError("Unrecognized Editorial Brain credential vault")
    payload = json.loads(unprotect_bytes(encoded[len(VAULT_MAGIC) :]).decode("utf-8"))
    if payload.get("version") != 1:
        raise RuntimeError("Unsupported Editorial Brain credential vault version")
    return payload


def _find_ccloud() -> str:
    located = shutil.which("ccloud")
    if located:
        return located
    app_data = os.environ.get("APPDATA")
    if app_data:
        candidate = Path(app_data) / "ccloud" / "ccloud.exe"
        if candidate.is_file():
            return str(candidate)
    raise RuntimeError("ccloud is not installed")


def fetch_passwordless_url(cluster_name: str) -> str:
    completed = subprocess.run(
        [
            _find_ccloud(),
            "cluster",
            "sql",
            cluster_name,
            "--database",
            DATABASE_NAME,
            "--connection-url",
            "--quiet",
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    for line in completed.stdout.splitlines():
        candidate = line.strip()
        if candidate.startswith(("postgres://", "postgresql://")):
            return candidate
    raise RuntimeError("ccloud did not return a CockroachDB connection URL")


def build_connection_url(base_url: str, username: str, password: str) -> str:
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname:
        raise ValueError("Invalid CockroachDB connection URL")
    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parsed.port}" if parsed.port else ""
    netloc = f"{quote(username, safe='')}:{quote(password, safe='')}@{host}{port}"
    return urlunsplit((parsed.scheme, netloc, f"/{DATABASE_NAME}", parsed.query, ""))


def _validate_passwords(fields: dict[str, list[str]]) -> tuple[str, str]:
    admin_password = fields.get("admin_password", [""])[0]
    app_password = fields.get("app_password", [""])[0]
    if not admin_password or not app_password:
        raise ValueError("Both passwords are required.")
    if admin_password != fields.get("admin_confirm", [""])[0]:
        raise ValueError("The editorial_admin passwords do not match.")
    if app_password != fields.get("app_confirm", [""])[0]:
        raise ValueError("The editorial_app passwords do not match.")
    return admin_password, app_password


def _html(message: str = "") -> bytes:
    error = f'<p class="error">{message}</p>' if message else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Editorial Brain credential setup</title>
<style>
body{{font:16px system-ui;background:#eef2ed;color:#17231b;margin:0;padding:2rem}}
main{{max-width:620px;margin:auto;background:white;padding:2rem;border-radius:16px;box-shadow:0 8px 30px #19351f20}}
label{{display:block;font-weight:650;margin-top:1rem}}input{{box-sizing:border-box;width:100%;padding:.75rem;margin-top:.35rem;border:1px solid #9aaa9d;border-radius:8px}}
button{{margin-top:1.5rem;padding:.8rem 1.1rem;border:0;border-radius:8px;background:#215b37;color:white;font-weight:700}}
.note{{color:#516158;font-size:.92rem}}.error{{color:#a11b1b;font-weight:700}}
</style></head><body><main><h1>Store CockroachDB credentials</h1>
<p>Saved locally with Windows DPAPI for this Windows account. Nothing is sent to AWS or the repository.</p>
{error}<form method="post" action="/save" autocomplete="off">
<label>editorial_admin password<input name="admin_password" type="password" autocomplete="new-password" required></label>
<label>Confirm editorial_admin password<input name="admin_confirm" type="password" autocomplete="new-password" required></label>
<label>editorial_app password<input name="app_password" type="password" autocomplete="new-password" required></label>
<label>Confirm editorial_app password<input name="app_confirm" type="password" autocomplete="new-password" required></label>
  <input type="hidden" name="token" value="{{token}}">
<button type="submit">Encrypt and save locally</button></form>
<p class="note">This page listens only on 127.0.0.1 and closes after a successful save.</p>
</main></body></html>""".encode("utf-8")


def _success_html() -> bytes:
    return b"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Saved</title></head>
<body><h1>Credentials encrypted and saved</h1><p>You can close this tab.</p></body></html>"""


def make_handler(*, token: str, base_url: str, vault_path: Path):
    class CredentialHandler(BaseHTTPRequestHandler):
        server_version = "EditorialBrainCredentialSetup/1"

        def log_message(self, _format: str, *_args: object) -> None:
            return

        def _headers(self, status: HTTPStatus, length: int) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                "base-uri 'none'; frame-ancestors 'none'",
            )
            self.end_headers()

        def _write(self, status: HTTPStatus, body: bytes) -> None:
            self._headers(status, len(body))
            self.wfile.write(body)

        def _valid_host(self) -> bool:
            if self.client_address[0] != "127.0.0.1":
                return False
            host = self.headers.get("Host", "").lower()
            if host == f"127.0.0.1:{self.server.server_port}":
                return True
            hostname = host.split(":", 1)[0]
            return hostname.endswith(".ts.net") and hostname.count(".") >= 2

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            if not self._valid_host() or self.path != f"/?{urlencode({'token': token})}":
                self._write(HTTPStatus.NOT_FOUND, b"Not found")
                return
            self._write(HTTPStatus.OK, _html().replace(b"{token}", token.encode("ascii")))

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            if not self._valid_host() or self.path != "/save":
                self._write(HTTPStatus.NOT_FOUND, b"Not found")
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if length <= 0 or length > MAX_FORM_BYTES:
                self._write(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, b"Invalid request")
                return
            fields = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)
            submitted_token = fields.get("token", [""])[0]
            if not hmac.compare_digest(submitted_token, token):
                self._write(HTTPStatus.FORBIDDEN, b"Forbidden")
                return
            try:
                admin_password, app_password = _validate_passwords(fields)
            except ValueError as error:
                body = _html(str(error)).replace(b"{token}", token.encode("ascii"))
                self._write(HTTPStatus.BAD_REQUEST, body)
                return

            save_vault(
                {
                    "version": 1,
                    "database": DATABASE_NAME,
                    "base_url": base_url,
                    "profiles": {
                        "admin": {"username": ADMIN_USER, "password": admin_password},
                        "app": {"username": APP_USER, "password": app_password},
                    },
                },
                vault_path,
            )
            self._write(HTTPStatus.OK, _success_html())
            threading.Thread(target=self.server.shutdown, daemon=True).start()

    return CredentialHandler


def serve_setup(
    cluster_name: str, *, open_browser: bool = True, vault_path: Path | None = None
) -> Path:
    destination = vault_path or default_vault_path()
    base_url = fetch_passwordless_url(cluster_name)
    token = secrets.token_urlsafe(32)
    handler = make_handler(token=token, base_url=base_url, vault_path=destination)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    url = f"http://127.0.0.1:{server.server_port}/?{urlencode({'token': token})}"
    print("Opening the loopback-only credential page. Press Ctrl+C to cancel.")
    if open_browser:
        webbrowser.open(url, new=1)
    else:
        print(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Credential setup cancelled.")
    finally:
        server.server_close()
    return destination


def connection_for(profile: str, path: Path | None = None) -> tuple[str, str]:
    payload = load_vault(path)
    profiles = payload["profiles"]
    if not isinstance(profiles, dict) or profile not in profiles:
        raise RuntimeError(f"Unknown credential profile: {profile}")
    selected = profiles[profile]
    if not isinstance(selected, dict):
        raise RuntimeError("Invalid credential profile")
    username = str(selected["username"])
    password = str(selected["password"])
    base_url = str(payload["base_url"])
    return build_connection_url(base_url, username, password), password


def _find_cockroach_sql() -> str:
    executable = shutil.which("cockroach-sql")
    if not executable:
        app_data = os.environ.get("APPDATA", "")
        candidate = Path(app_data) / "cockroach" / "cockroach-sql.exe"
        executable = str(candidate) if candidate.is_file() else None
    if not executable:
        raise RuntimeError("cockroach-sql is not installed")
    return executable


def _passwordless_url(full_url: str) -> str:
    parsed = urlsplit(full_url)
    passwordless_netloc = f"{quote(parsed.username or '', safe='')}@{parsed.hostname}"
    if parsed.port:
        passwordless_netloc += f":{parsed.port}"
    return urlunsplit(
        (parsed.scheme, passwordless_netloc, parsed.path, parsed.query, parsed.fragment)
    )


def run_sql(profile: str, sql_file: str | None, execute: str | None) -> int:
    full_url, password = connection_for(profile)
    command = [_find_cockroach_sql(), "--url", _passwordless_url(full_url)]
    if sql_file:
        command.extend(["--file", sql_file])
    if execute:
        command.extend(["--execute", execute])
    environment = os.environ.copy()
    environment["PGPASSWORD"] = password
    return subprocess.run(command, env=environment, check=False).returncode


def run_threshold_calibration(
    profile: str, aws_profile: str, region: str, output: str
) -> int:
    """Run the bounded calibration with a DPAPI-loaded URL kept out of argv and stdout."""
    full_url, _password = connection_for(profile)
    environment = os.environ.copy()
    environment["DATABASE_URL"] = full_url
    environment["AWS_PROFILE"] = aws_profile
    environment["AWS_REGION"] = region
    command = [
        sys.executable,
        str(Path(__file__).with_name("calibrate_thresholds.py")),
        "--region",
        region,
        "--out",
        output,
    ]
    return subprocess.run(command, env=environment, check=False).returncode


def run_retrieval_check(profile: str, aws_profile: str, region: str) -> int:
    """Run the bounded synthetic vector benchmark without putting the URL in argv."""
    full_url, _password = connection_for(profile)
    environment = os.environ.copy()
    environment["DATABASE_URL"] = full_url
    environment["AWS_PROFILE"] = aws_profile
    environment["AWS_REGION"] = region
    command = [
        sys.executable,
        str(Path(__file__).with_name("retrieval_check.py")),
        "--region",
        region,
    ]
    return subprocess.run(command, env=environment, check=False).returncode


def ingest_synthetic_corpus(
    profile: str, aws_profile: str, region: str, episode_id: int | None = None
) -> int:
    """Re-ingest the public sample corpus while keeping the DPAPI URL out of argv/stdout."""
    full_url, _password = connection_for(profile)
    environment = os.environ.copy()
    environment["DATABASE_URL"] = full_url
    environment["AWS_PROFILE"] = aws_profile
    environment["AWS_REGION"] = region
    corpus_path = Path(__file__).resolve().parents[1] / "sample-corpus" / "episodes"
    target = corpus_path / f"{episode_id}.md" if episode_id is not None else corpus_path
    if not target.exists():
        raise ValueError(f"Synthetic episode does not exist: {episode_id}")
    command = [
        sys.executable,
        str(Path(__file__).with_name("ingest_local.py")),
        str(target),
        "--region",
        region,
    ]
    return subprocess.run(command, env=environment, check=False).returncode


def rotate_admin_password(path: Path | None = None) -> int:
    """Rotate the SQL admin password without exposing it or risking an unrecoverable save gap."""
    destination = path or default_vault_path()
    pending = destination.with_name(f"{destination.name}.pending")
    if pending.exists():
        raise RuntimeError(f"Encrypted pending vault already exists at {pending}")

    payload = load_vault(destination)
    profiles = payload.get("profiles")
    if not isinstance(profiles, dict) or not isinstance(profiles.get("admin"), dict):
        raise RuntimeError("Credential vault does not contain an admin profile")
    current_url, current_password = connection_for("admin", destination)
    new_password = secrets.token_urlsafe(48)
    new_payload = json.loads(json.dumps(payload))
    new_payload["profiles"]["admin"]["password"] = new_password
    save_vault(new_payload, pending)

    environment = os.environ.copy()
    environment["PGPASSWORD"] = current_password
    alter_sql = f"ALTER USER {ADMIN_USER} WITH PASSWORD '{new_password}';\n"
    try:
        altered = subprocess.run(
            [_find_cockroach_sql(), "--url", _passwordless_url(current_url)],
            input=alter_sql,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
    except Exception:
        pending.unlink(missing_ok=True)
        raise
    if altered.returncode != 0:
        raise RuntimeError(
            f"Admin password rotation was not confirmed; encrypted recovery vault retained at {pending}"
        )

    base_url = str(new_payload["base_url"])
    new_url = build_connection_url(base_url, ADMIN_USER, new_password)
    verify_environment = os.environ.copy()
    verify_environment["PGPASSWORD"] = new_password
    verified = subprocess.run(
        [
            _find_cockroach_sql(),
            "--url",
            _passwordless_url(new_url),
            "--execute",
            "SELECT current_user",
        ],
        env=verify_environment,
        capture_output=True,
        text=True,
        check=False,
    )
    if verified.returncode != 0:
        raise RuntimeError(
            f"New admin credential could not be verified; encrypted recovery vault retained at {pending}"
        )
    os.replace(pending, destination)
    print("Admin password rotated and the DPAPI vault updated.")
    print("No credential value was displayed or stored in AWS.")
    return 0


def provision_report_reader(path: Path | None = None) -> int:
    """Create/rotate the SELECT-only report identity and retain its password only in DPAPI."""
    destination = path or default_vault_path()
    pending = destination.with_name(f"{destination.name}.report-pending")
    payload = load_vault(destination)
    profiles = payload.get("profiles")
    if not isinstance(profiles, dict) or not isinstance(profiles.get("admin"), dict):
        raise RuntimeError("Credential vault does not contain an admin profile")
    admin_url, admin_password = connection_for("admin", destination)
    if pending.exists():
        new_payload = load_vault(pending)
        pending_profiles = new_payload.get("profiles")
        report_profile = pending_profiles.get("report") if isinstance(pending_profiles, dict) else None
        if not isinstance(report_profile, dict) or report_profile.get("username") != REPORT_USER:
            raise RuntimeError("Encrypted pending vault does not contain the expected report profile")
        report_password = str(report_profile.get("password") or "")
        if not report_password:
            raise RuntimeError("Encrypted pending report profile does not contain a password")
    else:
        report_password = secrets.token_urlsafe(48)
        new_payload = json.loads(json.dumps(payload))
        new_payload["profiles"]["report"] = {
            "username": REPORT_USER,
            "password": report_password,
        }
        save_vault(new_payload, pending)

    # token_urlsafe cannot contain a quote; keep the explicit assertion next to the SQL boundary.
    if "'" in report_password:  # pragma: no cover - defensive invariant
        raise RuntimeError("Generated report password contained an unsafe SQL character")
    grants_sql = f"""\
BEGIN;
CREATE USER IF NOT EXISTS {REPORT_USER};
ALTER USER {REPORT_USER} WITH PASSWORD '{report_password}';
REVOKE ALL ON DATABASE {DATABASE_NAME} FROM {REPORT_USER};
GRANT CONNECT ON DATABASE {DATABASE_NAME} TO {REPORT_USER};
REVOKE ALL ON SCHEMA public FROM {REPORT_USER};
GRANT USAGE ON SCHEMA public TO {REPORT_USER};
REVOKE ALL ON TABLE public.review_runs, public.agent_audit_log FROM {REPORT_USER};
GRANT SELECT ON TABLE public.review_runs, public.agent_audit_log TO {REPORT_USER};
COMMIT;
"""
    environment = os.environ.copy()
    environment["PGPASSWORD"] = admin_password
    applied = subprocess.run(
        [_find_cockroach_sql(), "--url", _passwordless_url(admin_url)],
        input=grants_sql,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    if applied.returncode != 0:
        raise RuntimeError(
            f"Report grants were not confirmed; encrypted recovery vault retained at {pending}"
        )

    base_url = str(new_payload["base_url"])
    report_url = build_connection_url(base_url, REPORT_USER, report_password)
    verify_environment = os.environ.copy()
    verify_environment["PGPASSWORD"] = report_password
    privilege_query = """
SELECT
  current_user = 'editorial_report',
  has_database_privilege(current_user, 'editorial_brain', 'CONNECT'),
  NOT has_database_privilege(current_user, 'editorial_brain', 'CREATE'),
  has_schema_privilege(current_user, 'public', 'USAGE'),
  NOT has_schema_privilege(current_user, 'public', 'CREATE'),
  has_table_privilege(current_user, 'public.review_runs', 'SELECT'),
  NOT has_table_privilege(current_user, 'public.review_runs', 'INSERT'),
  NOT has_table_privilege(current_user, 'public.review_runs', 'UPDATE'),
  NOT has_table_privilege(current_user, 'public.review_runs', 'DELETE'),
  has_table_privilege(current_user, 'public.agent_audit_log', 'SELECT'),
  NOT has_table_privilege(current_user, 'public.agent_audit_log', 'INSERT'),
  NOT has_table_privilege(current_user, 'public.agent_audit_log', 'UPDATE'),
  NOT has_table_privilege(current_user, 'public.agent_audit_log', 'DELETE');
"""
    verified = subprocess.run(
        [
            _find_cockroach_sql(),
            "--url",
            _passwordless_url(report_url),
            "--format=csv",
            "--execute",
            privilege_query,
        ],
        env=verify_environment,
        capture_output=True,
        text=True,
        check=False,
    )
    result_lines = [line.strip().lower() for line in verified.stdout.splitlines() if line.strip()]
    values = result_lines[-1].split(",") if result_lines else []
    if verified.returncode != 0 or len(values) != 13 or any(value not in {"t", "true"} for value in values):
        raise RuntimeError(
            f"Report credential/grants could not be verified; encrypted recovery vault retained at {pending}"
        )

    os.replace(pending, destination)
    print("Report-only CockroachDB identity verified and the DPAPI vault updated.")
    print("The identity has SELECT on two report tables and no DML or object-creation grants.")
    print("No credential value was displayed or stored in AWS.")
    return 0


def sync_aws_secret(
    aws_profile: str,
    region: str,
    stack_name: str,
    *,
    vault_profile: str = "app",
    output_key: str = "DbSecretArn",
) -> int:
    """Store a DPAPI-vault URL without exposing it through argv, stdout, or a plaintext file."""
    import boto3

    if vault_profile not in {"app", "report"}:
        raise ValueError("Only app and report profiles may be synchronized to AWS")
    if output_key not in {"DbSecretArn", "ReportDbSecretArn"}:
        raise ValueError("Unexpected CloudFormation secret output key")
    application_url, _ = connection_for(vault_profile)
    session = boto3.Session(profile_name=aws_profile, region_name=region)
    cloudformation = session.client("cloudformation")
    stack = cloudformation.describe_stacks(StackName=stack_name)["Stacks"][0]
    outputs = {item["OutputKey"]: item["OutputValue"] for item in stack.get("Outputs", [])}
    secret_id = outputs.get(output_key)
    if not secret_id:
        raise RuntimeError(f"Stack {stack_name} does not have the required secret output")
    response = session.client("secretsmanager").put_secret_value(
        SecretId=secret_id,
        SecretString=json.dumps({"DATABASE_URL": application_url}),
    )
    if response.get("ResponseMetadata", {}).get("HTTPStatusCode") != HTTPStatus.OK:
        raise RuntimeError("Secrets Manager did not confirm the update")
    print(f"Database secret updated from the encrypted {vault_profile} profile.")
    print("No credential values or resource identifiers were displayed.")
    return 0


def status() -> int:
    path = default_vault_path()
    if not path.is_file():
        print("Credential vault is not configured.")
        return 1
    payload = load_vault(path)
    profiles = payload.get("profiles", {})
    profile_names = ", ".join(sorted(profiles)) if isinstance(profiles, dict) else "invalid"
    print(f"Credential vault is configured for {payload.get('database')} ({profile_names}).")
    print("No credential values were displayed.")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    setup_parser = subparsers.add_parser("setup", help="Open the loopback credential page")
    setup_parser.add_argument(
        "--cluster",
        required=True,
        help="Existing CockroachDB cluster name (runtime input; never stored in the repository)",
    )
    setup_parser.add_argument("--no-browser", action="store_true")
    subparsers.add_parser("status", help="Report whether the encrypted vault exists")
    subparsers.add_parser(
        "rotate-admin-password",
        help="Generate and apply a unique admin password retained only in the DPAPI vault",
    )
    subparsers.add_parser(
        "provision-report-reader",
        help="Create/rotate the report SELECT-only user and retain its password only in DPAPI",
    )
    secret_parser = subparsers.add_parser(
        "sync-aws-secret", help="Write the encrypted app profile to the existing AWS secret"
    )
    secret_parser.add_argument("--aws-profile", default="editorial-brain")
    secret_parser.add_argument("--region", default="us-west-2")
    secret_parser.add_argument("--stack", default="editorial-brain-data-plane")
    secret_parser.add_argument("--vault-profile", choices=("app", "report"), default="app")
    secret_parser.add_argument(
        "--output-key", choices=("DbSecretArn", "ReportDbSecretArn"), default="DbSecretArn"
    )
    sql_parser = subparsers.add_parser("sql", help="Run cockroach-sql with a vault profile")
    sql_parser.add_argument("--profile", choices=("admin", "app", "report"), required=True)
    action = sql_parser.add_mutually_exclusive_group()
    action.add_argument("--file")
    action.add_argument("--execute")
    calibration_parser = subparsers.add_parser(
        "calibrate-thresholds",
        help="Run live synthetic threshold calibration using the DPAPI app profile",
    )
    calibration_parser.add_argument("--profile", choices=("app",), default="app")
    calibration_parser.add_argument("--aws-profile", default="editorial-brain")
    calibration_parser.add_argument("--region", default="us-west-2")
    calibration_parser.add_argument("--output", default="build/threshold-calibration.json")
    retrieval_parser = subparsers.add_parser(
        "retrieval-check",
        help="Run the live synthetic vector benchmark using the DPAPI app profile",
    )
    retrieval_parser.add_argument("--profile", choices=("app",), default="app")
    retrieval_parser.add_argument("--aws-profile", default="editorial-brain")
    retrieval_parser.add_argument("--region", default="us-west-2")
    ingest_parser = subparsers.add_parser(
        "ingest-synthetic",
        help="Re-ingest the public synthetic corpus using the DPAPI app profile",
    )
    ingest_parser.add_argument("--profile", choices=("app",), default="app")
    ingest_parser.add_argument("--aws-profile", default="editorial-brain")
    ingest_parser.add_argument("--region", default="us-west-2")
    ingest_parser.add_argument("--episode", type=int)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.command == "setup":
        serve_setup(args.cluster, open_browser=not args.no_browser)
        return 0
    if args.command == "status":
        return status()
    if args.command == "sync-aws-secret":
        return sync_aws_secret(
            args.aws_profile,
            args.region,
            args.stack,
            vault_profile=args.vault_profile,
            output_key=args.output_key,
        )
    if args.command == "rotate-admin-password":
        return rotate_admin_password()
    if args.command == "provision-report-reader":
        return provision_report_reader()
    if args.command == "sql":
        return run_sql(args.profile, args.file, args.execute)
    if args.command == "calibrate-thresholds":
        return run_threshold_calibration(
            args.profile, args.aws_profile, args.region, args.output
        )
    if args.command == "retrieval-check":
        return run_retrieval_check(args.profile, args.aws_profile, args.region)
    if args.command == "ingest-synthetic":
        return ingest_synthetic_corpus(
            args.profile, args.aws_profile, args.region, args.episode
        )
    raise AssertionError("unreachable")


if __name__ == "__main__":
    raise SystemExit(main())
