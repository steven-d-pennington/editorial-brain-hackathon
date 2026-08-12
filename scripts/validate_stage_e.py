"""Run one bounded authenticated Stage E validation without printing credentials or tokens."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from editorial_brain.producer_demo import SCENARIO_ID

try:
    from scripts.judge_access import reveal, stack_output
except ModuleNotFoundError:  # Direct `python scripts/validate_stage_e.py` execution.
    from judge_access import reveal, stack_output

def request_json(
    url: str,
    *,
    token: str,
    visitor_token: str | None = None,
    method: str = "GET",
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    encoded = None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
    if visitor_token:
        headers["X-Demo-Visitor"] = visitor_token
    if encoded is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, data=encoded, headers=headers, method=method)
    try:
        with urlopen(request, timeout=20) as response:  # noqa: S310 - stack-owned HTTPS URL
            return response.status, json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        payload = json.loads(error.read().decode("utf-8"))
        return error.code, payload


def request_with_transient_retry(
    url: str,
    *,
    token: str,
    visitor_token: str | None = None,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    attempts: int = 5,
    delay_seconds: float = 1.0,
) -> tuple[int, dict[str, Any]]:
    """Retry only transient gateway/concurrency responses for an idempotent demo request."""

    for attempt in range(attempts):
        status, payload = request_json(
            url,
            token=token,
            visitor_token=visitor_token,
            method=method,
            body=body,
        )
        if status not in {429, 500, 502, 503, 504} or attempt == attempts - 1:
            return status, payload
        time.sleep(delay_seconds)
    raise AssertionError("bounded transient retry loop exhausted unexpectedly")


def validate(
    *,
    profile: str,
    region: str,
    stack_name: str,
    timeout_seconds: int = 1200,
    poll_seconds: int = 10,
    inspect_only: bool = False,
) -> dict[str, Any]:
    import boto3  # noqa: PLC0415

    username, password = reveal()
    session = boto3.Session(profile_name=profile, region_name=region)
    cfn = session.client("cloudformation")
    pool_id = stack_output(cfn, stack_name, "JudgeUserPoolId")
    client_id = stack_output(cfn, stack_name, "CognitoClientId")
    api_base = stack_output(cfn, stack_name, "ProducerApiBase").rstrip("/")
    auth = session.client("cognito-idp").admin_initiate_auth(
        UserPoolId=pool_id,
        ClientId=client_id,
        AuthFlow="ADMIN_USER_PASSWORD_AUTH",
        AuthParameters={"USERNAME": username, "PASSWORD": password},
    )
    token = auth["AuthenticationResult"]["AccessToken"]

    status, scenario = request_json(f"{api_base}/api/demo/scenario", token=token)
    scenario_data = scenario.get("data", {})
    scenario_id = scenario_data.get("scenario", {}).get("scenario_id")
    visitor_token = scenario_data.get("visitor_token")
    valid_stage_f = bool(visitor_token) and str(scenario_id).startswith("planted-review-")
    if status != 200 or (scenario_id != SCENARIO_ID and not valid_stage_f):
        raise RuntimeError(f"authenticated scenario check failed safely with HTTP {status}")
    if inspect_only:
        data = scenario["data"]
        return {
            "state": "unstarted" if data.get("job") is None else data["job"]["state"],
            "scenario_version": data["scenario"]["scenario_version"],
            "job_present": data.get("job") is not None,
        }

    body = {"scenario_id": scenario_id}
    first_status, first = request_json(
        f"{api_base}/api/demo/reviews",
        token=token,
        visitor_token=visitor_token,
        method="POST",
        body=body,
    )
    second_status, second = request_with_transient_retry(
        f"{api_base}/api/demo/reviews",
        token=token,
        visitor_token=visitor_token,
        method="POST",
        body=body,
    )
    if first_status not in {200, 202} or second_status != 200:
        raise RuntimeError(
            f"bounded start failed safely with HTTP {first_status}/{second_status}"
        )
    first_data = first["data"]
    second_data = second["data"]
    job_id = first_data["job"]["job_id"]
    if job_id != second_data["job"]["job_id"] or second_data["created"]:
        raise RuntimeError("transactional idempotency check failed")
    print(
        "START authenticated=true "
        f"first_created={str(first_data['created']).lower()} "
        f"second_created={str(second_data['created']).lower()} same_job=true",
        flush=True,
    )

    deadline = time.monotonic() + timeout_seconds
    last_state = None
    while time.monotonic() < deadline:
        job_status, payload = request_with_transient_retry(
            f"{api_base}/api/demo/jobs/{job_id}",
            token=token,
            visitor_token=visitor_token,
            attempts=5,
            delay_seconds=1.0,
        )
        if job_status != 200:
            raise RuntimeError(f"job status failed safely with HTTP {job_status}")
        job = payload["data"]["job"]
        if job["state"] != last_state:
            print(f"STATE {job['state']} stage={_running_stage(job)}", flush=True)
            last_state = job["state"]
        if job["state"] == "complete":
            return {
                "job_id": job_id,
                "run_id": job["result_run_id"],
                "state": "complete",
                "same_job": True,
                "first_created": bool(first_data["created"]),
                "second_created": bool(second_data["created"]),
            }
        if job["state"] == "failed":
            raise RuntimeError(f"bounded review failed safely: {job.get('safe_error_code')}")
        time.sleep(poll_seconds)
    raise TimeoutError("bounded Stage E validation did not reach a terminal state")


def _running_stage(job: dict[str, Any]) -> str:
    for stage in job.get("stages", []):
        if stage.get("status") in {"running", "failed"}:
            return str(stage.get("key"))
    return "complete" if job.get("state") == "complete" else "unknown"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="editorial-brain")
    parser.add_argument("--region", default="us-west-2")
    parser.add_argument("--stack", default="editorial-brain-producer-demo")
    parser.add_argument("--timeout-seconds", type=int, default=1200)
    parser.add_argument("--poll-seconds", type=int, default=10)
    parser.add_argument(
        "--inspect-only",
        action="store_true",
        help="Authenticate and inspect the canonical scenario without creating a review job.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    result = validate(
        profile=args.profile,
        region=args.region,
        stack_name=args.stack,
        timeout_seconds=args.timeout_seconds,
        poll_seconds=args.poll_seconds,
        inspect_only=args.inspect_only,
    )
    if args.inspect_only:
        print(
            f"INSPECT authenticated=true scenario_version={result['scenario_version']} "
            f"job_present={str(result['job_present']).lower()} state={result['state']}",
            flush=True,
        )
        return 0
    print(
        f"COMPLETE state={result['state']} run_id={result['run_id']} "
        f"same_job={str(result['same_job']).lower()}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
