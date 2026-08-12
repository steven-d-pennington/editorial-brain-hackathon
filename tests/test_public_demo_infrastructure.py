"""Local policy checks for the unexecuted Stage D public-demo infrastructure."""

from __future__ import annotations

from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
DEMO = (ROOT / "infra" / "public-demo.yaml").read_text(encoding="utf-8")
MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8")


def _target(name: str) -> str:
    match = re.search(
        rf"(?ms)^{re.escape(name)}:[^\n]*\n(.*?)(?=^[A-Za-z][A-Za-z0-9_-]*:|\Z)",
        MAKEFILE,
    )
    assert match, f"missing Make target: {name}"
    return match.group(0)


def _resource(name: str, following: str) -> str:
    return DEMO.split(f"  {name}:", 1)[1].split(f"  {following}:", 1)[0]


def test_ui_bucket_stays_private_and_cloudfront_only():
    bucket = _resource("UiBucket", "UiOriginAccessControl")
    assert "ObjectOwnership: BucketOwnerEnforced" in bucket
    for setting in ("BlockPublicAcls", "BlockPublicPolicy", "IgnorePublicAcls", "RestrictPublicBuckets"):
        assert f"{setting}: true" in bucket
    assert "WebsiteConfiguration" not in DEMO

    oac = _resource("UiOriginAccessControl", "UiCachePolicy")
    assert "OriginAccessControlOriginType: s3" in oac
    assert "SigningBehavior: always" in oac
    assert "SigningProtocol: sigv4" in oac

    policy = _resource("UiBucketPolicy", "ReportDbSecret")
    assert "Principal:\n              Service: cloudfront.amazonaws.com" in policy
    assert "AWS:SourceArn:" in policy
    assert "Action: s3:GetObject" in policy
    assert "Sid: DenyInsecureTransport" in policy
    assert "'aws:SecureTransport': 'false'" in policy


def test_cloudfront_is_https_only_at_the_viewer_and_has_bounded_cache_and_headers():
    distribution = _resource("UiDistribution", "UiBucketPolicy")
    assert "AllowedMethods: [GET, HEAD]" in distribution
    assert "ViewerProtocolPolicy: redirect-to-https" in distribution
    assert "PriceClass: PriceClass_100" in distribution
    assert "Logging:" not in distribution

    cache = _resource("UiCachePolicy", "UiResponseHeadersPolicy")
    assert "DefaultTTL: 0" in cache
    assert "MaxTTL: 60" in cache
    assert "CookieBehavior: none" in cache
    assert "QueryStringBehavior: none" in cache

    headers = _resource("UiResponseHeadersPolicy", "UiDistribution")
    for control in (
        "ContentSecurityPolicy",
        "ContentTypeOptions",
        "FrameOptions",
        "ReferrerPolicy",
        "StrictTransportSecurity",
    ):
        assert control in headers
    assert "object-src 'none'" in headers
    assert "frame-ancestors 'none'" in headers


def test_report_api_uses_its_own_empty_secret_and_minimal_runtime_role():
    secret = _resource("ReportDbSecret", "ReportApiRole")
    assert "report-db-connection" in secret
    assert "UNSET-populate-report-readonly-secret" in secret
    assert "GenerateSecretString" not in secret

    role = _resource("ReportApiRole", "ReportLogGroup")
    assert role.count("secretsmanager:GetSecretValue") == 1
    assert "logs:CreateLogStream" in role
    assert "logs:PutLogEvents" in role
    assert role.count("dynamodb:GetItem") == 1
    assert role.count("dynamodb:Scan") == 1
    assert "ProducerJobsTableName" in role
    for forbidden in ("s3:", "bedrock:", "dynamodb:Put", "dynamodb:Update", "dynamodb:Query", "sqs:", "secretsmanager:Put"):
        assert forbidden not in role
    assert "Resource: '*'" not in role


def test_report_function_is_fail_closed_outside_a_vpc_and_has_no_write_service():
    function = _resource("ReportFunction", "ReportFunctionUrl")
    assert "Handler: editorial_brain.report_api_handler.lambda_handler" in function
    assert "ReservedConcurrentExecutions: !Ref ReportReservedConcurrency" in function
    assert "REPORT_PUBLIC_RUN_IDS: !Ref PublicRunId" in function
    assert "REPORT_PRODUCER_JOBS_TABLE: !Ref ProducerJobsTableName" in function
    assert "REPORT_UI_ORIGIN: !Sub 'https://${UiDistribution.DomainName}'" in function
    assert "MemorySize: 512" in function
    assert "Timeout: 15" in function

    concurrency = DEMO.split("  ReportReservedConcurrency:", 1)[1].split("  LogRetentionDays:", 1)[0]
    assert "Default: 0" in concurrency
    assert "MinValue: 0" in concurrency
    assert "MaxValue: 2" in concurrency

    for forbidden in (
        "AWS::EC2::",
        "AWS::ApiGateway",
        "AWS::WAF",
        "VpcConfig",
        "NatGateway",
        "bedrock:InvokeModel",
        "s3:PutObject",
    ):
        assert forbidden not in DEMO


def test_anonymous_url_uses_handler_cors_and_has_both_required_permissions():
    url = _resource("ReportFunctionUrl", "ReportFunctionUrlPermission")
    assert "AuthType: NONE" in url
    assert "Cors:" not in url
    assert "CORS is emitted by report_api_handler" in url

    url_permission = _resource("ReportFunctionUrlPermission", "ReportFunctionInvokePermission")
    invoke_permission = DEMO.split("  ReportFunctionInvokePermission:", 1)[1].split("Outputs:", 1)[0]
    assert "Action: lambda:InvokeFunctionUrl" in url_permission
    assert "FunctionUrlAuthType: NONE" in url_permission
    assert "Action: lambda:InvokeFunction" in invoke_permission
    assert "InvokedViaFunctionUrl: true" in invoke_permission


def test_stage_d_workflow_is_profile_bound_and_never_executes_a_change_set():
    package = _target("package-public-demo")
    change_set = _target("public-demo-change-set")
    publish = _target("publish-public-ui")

    assert "$(AWS) cloudformation package" in package
    assert "infra/public-demo.yaml" in package
    assert "$(AWS) cloudformation create-change-set" in change_set
    assert "$(AWS) cloudformation describe-change-set" in change_set
    assert "ParameterKey=PublicRunId,ParameterValue=$(PUBLIC_RUN_ID)" in change_set
    assert "ParameterKey=ProducerJobsTableName,ParameterValue=$(PRODUCER_JOBS_TABLE)" in change_set
    assert "ParameterKey=ReportReservedConcurrency,ParameterValue=$(REPORT_RESERVED_CONCURRENCY)" in change_set
    assert "execute-change-set" not in package + change_set + publish
    assert "$(AWS) s3 sync" in publish
    assert "--delete" in publish

    validate = _target("validate-local")
    assert "$(AWS)" not in validate
    assert "DATABASE_URL" not in validate


def test_stage_d_teardown_requires_exact_confirmation_and_resolved_bucket():
    target = _target("destroy-public-demo")
    assert "CONFIRM_DESTROY=$(PROJECT)" in target
    assert "$(call stack_output,$(PUBLIC_DEMO_STACK),UiBucketName)" in target
    assert "s3 rm s3://$(UI_BUCKET)/ --recursive" in target
    assert "stack-delete-complete" in target


def test_report_credential_workflow_is_separate_and_profile_bound():
    provision = _target("provision-report-reader")
    sync = _target("set-report-db-secret")
    assert "provision-report-reader" in provision
    assert "$(PUBLIC_DEMO_STACK)" in sync
    assert "--vault-profile report" in sync
    assert "--output-key ReportDbSecretArn" in sync
    assert "ReportDbSecretArn:" in DEMO
