"""Local policy checks for the Stage B CloudFormation and Make workflow."""

from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
DATA = (ROOT / "infra" / "data-plane.yaml").read_text(encoding="utf-8")
COMPUTE = (ROOT / "infra" / "compute.yaml").read_text(encoding="utf-8")
MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8")
REQUIREMENTS = (ROOT / "src" / "requirements.txt").read_text(encoding="utf-8")


def _target(name: str) -> str:
    match = re.search(
        rf"(?ms)^{re.escape(name)}:[^\n]*\n(.*?)(?=^[A-Za-z][A-Za-z0-9_-]*:|\Z)",
        MAKEFILE,
    )
    assert match, f"missing Make target: {name}"
    return match.group(0)


def test_buckets_enforce_owner_control_tls_and_approved_retention():
    assert DATA.count("ObjectOwnership: BucketOwnerEnforced") == 2
    assert DATA.count("Sid: DenyInsecureTransport") == 2
    assert DATA.count("'aws:SecureTransport': 'false'") == 2
    assert "NoncurrentDays: 90" in DATA
    assert "ExpirationInDays: 30" in DATA
    assert "NoncurrentVersionExpirationInDays" not in DATA


def test_approved_tags_and_defaults_are_present_on_both_stacks():
    for template in (DATA, COMPUTE):
        assert re.search(r"(?m)^  Environment:\n    Type: String\n    Default: demo$", template)
        assert re.search(r"(?m)^  Owner:\n    Type: String\n    Default: Steven$", template)
        for tag in ("Project", "Environment", "Owner", "ManagedBy"):
            assert f"Key: {tag}" in template
        assert "Value: CloudFormation" in template


def test_execution_roles_can_send_only_to_their_named_dlqs():
    assert DATA.count("Action: sqs:SendMessage") == 2
    assert (
        "arn:${AWS::Partition}:sqs:${AWS::Region}:${AWS::AccountId}:"
        "${ProjectName}-ingest-dlq"
    ) in DATA
    assert (
        "arn:${AWS::Partition}:sqs:${AWS::Region}:${AWS::AccountId}:"
        "${ProjectName}-review-dlq"
    ) in DATA
    assert not re.search(r"Action: sqs:SendMessage\s+Resource: ['\"]?\*", DATA)


def test_bedrock_permissions_use_verified_exact_profiles_and_models():
    assert "foundation-model/anthropic.*" not in DATA
    assert "inference-profile/*" not in DATA
    assert "bedrock:*::foundation-model" not in DATA
    assert "foundation-model/${ExtractionFoundationModelId}" in DATA
    assert "foundation-model/${SynthesisFoundationModelId}" in DATA
    assert "inference-profile/${ExtractionModelId}" in DATA
    assert "inference-profile/${SynthesisModelId}" in DATA
    assert "Default: anthropic.claude-haiku-4-5-20251001-v1:0" in DATA
    assert "Default: anthropic.claude-sonnet-5" in DATA
    for region in ("us-east-1", "us-east-2", "us-west-2"):
        assert f"bedrock:{region}::foundation-model/${{ExtractionFoundationModelId}}" in DATA
        assert f"bedrock:{region}::foundation-model/${{SynthesisFoundationModelId}}" in DATA


def test_compute_retention_and_guardrails_match_approved_values():
    assert "Default: 14" in COMPUTE
    assert COMPUTE.count("MessageRetentionPeriod: 1209600") == 2
    concurrency = re.search(
        r"(?ms)^  ReservedConcurrency:\n(.*?)(?=^  [A-Za-z][A-Za-z0-9]+:)", COMPUTE
    ).group(1)
    assert "Default: 0" in concurrency
    assert "MinValue: 0" in concurrency
    assert COMPUTE.count("ReservedConcurrentExecutions: !Ref ReservedConcurrency") == 2
    assert "RESERVED_CONCURRENCY ?= 0" in MAKEFILE
    assert "ParameterKey=ReservedConcurrency,ParameterValue=$(RESERVED_CONCURRENCY)" in _target(
        "compute-change-set"
    )
    assert "MinValue: 3" in COMPUTE  # C2_TOP_K invariant
    change_set = _target("compute-change-set")
    assert "C1_SIMILARITY_THRESHOLD     ?= 0.60" in MAKEFILE
    assert "C2_SIMILARITY_THRESHOLD     ?= 0.36" in MAKEFILE
    assert "ParameterKey=C1SimilarityThreshold,ParameterValue=$(C1_SIMILARITY_THRESHOLD)" in change_set
    assert "ParameterKey=C2SimilarityThreshold,ParameterValue=$(C2_SIMILARITY_THRESHOLD)" in change_set
    assert "ParameterKey=C2TopK,ParameterValue=$(C2_TOP_K)" in change_set
    assert COMPUTE.count("MemorySize: 1024") == 2
    assert COMPUTE.count("Timeout: 900") == 2
    assert "AWS::SQS::QueuePolicy" not in COMPUTE
    assert "IngestFunctionArn:" not in COMPUTE
    assert "ReviewFunctionArn:" not in COMPUTE
    assert "DlqUrl:" not in COMPUTE


def test_stage_b_does_not_add_network_or_public_demo_resources():
    combined = DATA + COMPUTE
    forbidden = (
        "AWS::EC2::",
        "AWS::ApiGateway",
        "AWS::CloudFront",
        "AWS::WAF",
        "AWS::Lambda::Url",
        "FunctionUrlConfig",
        "VpcConfig",
        "NatGateway",
    )
    for marker in forbidden:
        assert marker not in combined
    assert COMPUTE.count("Type: AWS::Lambda::Function") == 2


def test_aws_commands_are_profile_and_region_bound():
    assert "PROFILE        ?= editorial-brain" in MAKEFILE
    assert "REGION         ?= us-west-2" in MAKEFILE
    assert "AWS            := aws --profile $(PROFILE) --region $(REGION)" in MAKEFILE
    assert re.search(r"(?m)^AWS\s*:=", MAKEFILE).group(0)
    assert not re.search(r"(?m)^\s*@?aws\s", MAKEFILE)


def test_local_validation_has_no_aws_or_database_dependency():
    target = _target("validate-local")
    header = target.splitlines()[0]
    assert all(dep in header for dep in ("test", "dry-run", "lint-cfn"))
    assert "$(AWS)" not in target
    assert "DATABASE_URL" not in target


def test_no_stack_execution_target_exists():
    assert "cloudformation deploy" not in MAKEFILE
    assert "cloudformation execute-change-set" not in MAKEFILE
    deploy = _target("deploy")
    assert "exit 2" in deploy
    for name in ("data-change-set", "compute-change-set", "public-demo-change-set"):
        target = _target(name)
        assert "create-change-set" in target
        assert "describe-change-set" in target
        assert "cloudformation execute-change-set" not in target
        assert "LogicalResourceId:LogicalResourceId" in target
        assert "--output table" in target
    destroy = _target("destroy")
    assert "CONFIRM_DESTROY=$(PROJECT)" in destroy


def test_synthetic_draft_upload_is_exact_and_separate_from_episode_sync():
    upload = _target("upload-sample-draft")
    assert "sample-corpus/drafts/1010-draft.md" in upload
    assert "drafts/SAMPLE/1010-draft.md" in upload
    assert "sync" not in upload
    episodes = _target("upload-sample")
    assert "sample-corpus/episodes/" in episodes
    assert "drafts/" not in episodes
    review = _target("review-lambda")
    assert '"script_key":"drafts/SAMPLE/1010-draft.md"' in review
    ingest_policy, review_policy = DATA.split("  ReviewRole:", 1)
    assert "${ScriptsBucket.Arn}/drafts/SAMPLE/1010-draft.md" not in ingest_policy
    assert "${ScriptsBucket.Arn}/drafts/SAMPLE/1010-draft.md" in review_policy
    judge_upload = _target("upload-judge-draft")
    assert "sample-corpus/drafts/1011-draft.md" in judge_upload
    assert "drafts/SAMPLE/1011-draft.md" in judge_upload
    assert "ScriptsBucketName" in judge_upload
    assert "sync" not in judge_upload
    assert "${ScriptsBucket.Arn}/drafts/SAMPLE/1011-draft.md" not in ingest_policy
    assert "${ScriptsBucket.Arn}/drafts/SAMPLE/1011-draft.md" in review_policy
    assert "${ScriptsBucket.Arn}/drafts/*" not in DATA


def test_aws_context_guard_is_exact_and_hides_account_id():
    guard = _target("require-aws-context")
    assert "'$(PROFILE)'=='editorial-brain'" in guard
    assert "'$(REGION)'=='us-west-2'" in guard
    assert "get-caller-identity" in guard
    assert 'length(Account)' in guard
    assert "--query Account" not in guard
    assert "require-aws-context" in _target("upload-judge-draft")


def test_cross_stack_contract_is_preserved():
    exports = set(re.findall(r"Export: \{ Name: !Sub '([^']+)' \}", DATA))
    imports = set(re.findall(r"Fn::ImportValue: !Sub '([^']+)'", COMPUTE))
    expected = {
        "${ProjectName}-scripts-bucket",
        "${ProjectName}-db-secret-arn",
        "${ProjectName}-ingest-role-arn",
        "${ProjectName}-review-role-arn",
    }
    assert expected <= exports
    assert expected <= imports


def test_lambda_python312_cross_build_pins_marker_sensitive_runtime_dependency():
    assert "--python-version 3.12" in _target("build")
    assert re.search(r"(?m)^typing_extensions==[0-9.]+$", REQUIREMENTS)
    assert (ROOT / "src" / "editorial_brain" / "certs" / "cockroach-cloud-ca.crt").is_file()
