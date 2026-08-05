"""Provision or reveal the shared Stage E judge login without writing plaintext to disk.

`provision` generates a strong password, sets it directly with Cognito through the configured SSO
profile, and stores the only local copy with Windows DPAPI. `show` is deliberately interactive and
must be run by the owner in a private terminal; automation must never capture its output.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import string
import sys

try:
    from scripts.local_credential_vault import load_vault, save_vault
except ModuleNotFoundError:  # Direct `python scripts/judge_access.py` execution.
    from local_credential_vault import load_vault, save_vault


USERNAME = "judge"


def default_vault_path() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise RuntimeError("LOCALAPPDATA is required on Windows")
    return Path(local_app_data) / "EditorialBrain" / "judge-access.dpapi"


def generate_password() -> str:
    required = [
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.digits),
        secrets.choice("!@#$%^&*()-_=+"),
    ]
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*()-_=+"
    required.extend(secrets.choice(alphabet) for _ in range(20))
    secrets.SystemRandom().shuffle(required)
    return "".join(required)


def stack_output(client, stack_name: str, output_key: str) -> str:
    stacks = client.describe_stacks(StackName=stack_name).get("Stacks", [])
    if len(stacks) != 1:
        raise RuntimeError("Stage E stack was not found")
    outputs = {row["OutputKey"]: row["OutputValue"] for row in stacks[0].get("Outputs", [])}
    value = outputs.get(output_key, "")
    if not value:
        raise RuntimeError(f"Stage E stack output is missing: {output_key}")
    return value


def provision(*, profile: str, region: str, stack_name: str, path: Path | None = None) -> Path:
    import boto3  # noqa: PLC0415

    session = boto3.Session(profile_name=profile, region_name=region)
    pool_id = stack_output(session.client("cloudformation"), stack_name, "JudgeUserPoolId")
    password = generate_password()
    cognito = session.client("cognito-idp")
    try:
        cognito.admin_create_user(
            UserPoolId=pool_id,
            Username=USERNAME,
            TemporaryPassword=password,
            MessageAction="SUPPRESS",
        )
    except cognito.exceptions.UsernameExistsException:
        pass
    cognito.admin_set_user_password(
        UserPoolId=pool_id,
        Username=USERNAME,
        Password=password,
        Permanent=True,
    )
    destination = path or default_vault_path()
    save_vault(
        {
            "version": 1,
            "kind": "editorial-brain-stage-e-judge",
            "username": USERNAME,
            "password": password,
        },
        destination,
    )
    return destination


def reveal(path: Path | None = None) -> tuple[str, str]:
    payload = load_vault(path or default_vault_path())
    if payload.get("kind") != "editorial-brain-stage-e-judge":
        raise RuntimeError("Unrecognized Stage E judge credential vault")
    return str(payload["username"]), str(payload["password"])


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("provision")
    create.add_argument("--profile", default="editorial-brain")
    create.add_argument("--region", default="us-west-2")
    create.add_argument("--stack", default="editorial-brain-producer-demo")
    sub.add_parser("show")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.command == "provision":
        destination = provision(profile=args.profile, region=args.region, stack_name=args.stack)
        print(f"Judge login provisioned; encrypted local vault: {destination}")
        print("No password was printed. Run `python scripts/judge_access.py show` privately when needed.")
        return 0
    if not sys.stdin.isatty():
        raise RuntimeError("Refusing to reveal credentials outside an interactive terminal")
    username, password = reveal()
    print(json.dumps({"username": username, "password": password}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
