"""Local policy checks for the authenticated Stage E CloudFormation boundary."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / "infra" / "producer-demo.yaml").read_text(encoding="utf-8")
MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8")


def test_stage_e_is_authenticated_bounded_and_disabled_by_default():
    assert "UserPoolTier: LITE" in TEMPLATE
    assert "AllowAdminCreateUserOnly: true" in TEMPLATE
    assert "GenerateSecret: false" in TEMPLATE
    assert "ALLOW_ADMIN_USER_PASSWORD_AUTH" in TEMPLATE
    assert TEMPLATE.count("AuthorizationType: JWT") == 3
    assert "Default: 'false'" in TEMPLATE
    assert "ReservedConcurrentExecutions: 1" in TEMPLATE
    assert "ThrottlingRateLimit: 1" in TEMPLATE
    assert "PINNED_DRAFT_KEY: drafts/SAMPLE/1011-draft.md" in TEMPLATE
    assert "s3:PutObject" not in TEMPLATE
    assert "bedrock:InvokeModel" not in TEMPLATE
    assert "secretsmanager:" not in TEMPLATE
    assert TEMPLATE.count("Resource: '*'") == 1
    assert "Action: dynamodb:ListStreams\n                Resource: '*'" in TEMPLATE


def test_job_gate_is_pay_per_request_expiring_and_has_no_paid_addons():
    assert "BillingMode: PAY_PER_REQUEST" in TEMPLATE
    assert "StreamViewType: NEW_IMAGE" in TEMPLATE
    assert "StartingPosition: TRIM_HORIZON" in TEMPLATE
    assert "Condition: AnyLauncherEnabled" in TEMPLATE
    assert "StageFIsEnabled" in TEMPLATE
    assert "CampaignMaxExecutions" in TEMPLATE
    assert "AnyLauncherEnabled" in TEMPLATE
    assert "AttributeName: expires_at" in TEMPLATE
    assert "Enabled: true" in TEMPLATE
    for forbidden in (
        "PointInTimeRecoverySpecification",
        "AWS::WAF",
        "AWS::EC2::",
        "VpcConfig",
        "NatGateway",
        "ProvisionedConcurrency",
        "AWS::StepFunctions",
    ):
        assert forbidden not in TEMPLATE


def test_stage_e_workflow_is_profile_bound_and_no_execute():
    assert "package-producer-demo:" in MAKEFILE
    assert "producer-demo-change-set:" in MAKEFILE
    assert "--template-file infra/producer-demo.yaml" in MAKEFILE
    assert "ParameterKey=StageEEnabled,ParameterValue=$(STAGE_E_ENABLED)" in MAKEFILE
    assert "scripts/stage_f_registry.py package" in MAKEFILE
    assert "scripts/stage_f_registry.py upload" in MAKEFILE
    assert "sample-corpus/drafts/1022-draft.md; do" not in MAKEFILE
    assert "cloudformation execute-change-set" not in MAKEFILE
    assert "infra/producer-demo.yaml" in MAKEFILE
