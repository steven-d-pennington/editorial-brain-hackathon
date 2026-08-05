"""Local Stage E judge-credential workflow tests; no AWS calls or plaintext files."""

from __future__ import annotations

from types import SimpleNamespace
import sys

from scripts import judge_access


def test_generated_password_satisfies_cognito_policy():
    password = judge_access.generate_password()
    assert len(password) == 24
    assert any(char.islower() for char in password)
    assert any(char.isupper() for char in password)
    assert any(char.isdigit() for char in password)
    assert any(not char.isalnum() for char in password)


def test_provision_sets_permanent_password_and_saves_only_through_dpapi(monkeypatch, tmp_path):
    calls = []
    stored = {}

    class Cognito:
        exceptions = SimpleNamespace(UsernameExistsException=RuntimeError)

        def admin_create_user(self, **kwargs):
            calls.append(("create", kwargs))

        def admin_set_user_password(self, **kwargs):
            calls.append(("set", kwargs))

    class CloudFormation:
        def describe_stacks(self, **kwargs):
            return {"Stacks": [{"Outputs": [{"OutputKey": "JudgeUserPoolId", "OutputValue": "pool"}]}]}

    class Session:
        def __init__(self, **kwargs):
            assert kwargs == {"profile_name": "editorial-brain", "region_name": "us-west-2"}

        def client(self, name):
            return CloudFormation() if name == "cloudformation" else Cognito()

    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(Session=Session))
    monkeypatch.setattr(judge_access, "generate_password", lambda: "A-safe-generated-password-7!")
    monkeypatch.setattr(judge_access, "save_vault", lambda payload, path: stored.update(payload) or path)
    path = tmp_path / "judge.dpapi"

    result = judge_access.provision(
        profile="editorial-brain",
        region="us-west-2",
        stack_name="editorial-brain-producer-demo",
        path=path,
    )

    assert result == path
    assert calls[0][1]["MessageAction"] == "SUPPRESS"
    assert calls[1][1]["Permanent"] is True
    assert stored["kind"] == "editorial-brain-stage-e-judge"
    assert stored["password"] == "A-safe-generated-password-7!"
