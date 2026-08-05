"""Exponential backoff with full jitter (PRD §9: "retries with backoff on Bedrock throttling").

This matters more than it looks. The Sprint 3 backfill embeds a 300-episode corpus — tens of
thousands of Bedrock calls — and Bedrock throttles on sustained volume. Without backoff the backfill
fails partway through; with naive fixed backoff, every retrying worker retries in lockstep and the
throttle never clears. Full jitter spreads them out.
"""

from __future__ import annotations

import random
import time
from typing import Callable, Iterable, TypeVar

T = TypeVar("T")

# Bedrock/botocore error codes worth retrying. Anything else (AccessDenied, ValidationException)
# is a bug or a misconfiguration and retrying it just wastes time and money.
RETRYABLE_ERROR_CODES = frozenset(
    {
        "ThrottlingException",
        "TooManyRequestsException",
        "ServiceUnavailableException",
        "ServiceQuotaExceededException",
        "ModelNotReadyException",
        "ModelTimeoutException",
        "InternalServerException",
        "RequestTimeout",
        "RequestTimeoutException",
    }
)


class RetryExhausted(Exception):
    """Raised when every attempt failed. Chains the last underlying error."""


def error_code(exc: BaseException) -> str | None:
    """Extract an AWS error code without importing botocore.

    botocore's ClientError carries `.response['Error']['Code']`. Reading it duck-typed keeps this
    module importable — and unit-testable — in an environment with no AWS SDK installed.
    """
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        code = response.get("Error", {}).get("Code")
        if code:
            return str(code)
    return type(exc).__name__


def is_retryable(exc: BaseException, extra_codes: Iterable[str] = ()) -> bool:
    code = error_code(exc)
    if code is None:
        return False
    return code in RETRYABLE_ERROR_CODES or code in set(extra_codes)


def retry_call(
    fn: Callable[[], T],
    *,
    max_attempts: int = 6,
    base_delay: float = 0.5,
    max_delay: float = 20.0,
    retryable: Callable[[BaseException], bool] = is_retryable,
    sleep: Callable[[float], None] = time.sleep,
    jitter: Callable[[], float] = random.random,
    on_retry: Callable[[int, float, BaseException], None] | None = None,
) -> T:
    """Call `fn`, retrying retryable failures with exponentially backed-off, fully jittered delays.

    `sleep` and `jitter` are injectable so tests can run instantly and deterministically.
    """
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")

    last_exc: BaseException | None = None
    for attempt in range(max_attempts):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - classification is delegated to `retryable`
            last_exc = exc
            if not retryable(exc):
                raise
            if attempt == max_attempts - 1:
                break
            # Full jitter: sleep uniformly in [0, capped_backoff) rather than at the cap, so
            # concurrent callers desynchronize instead of retrying together.
            capped = min(max_delay, base_delay * (2**attempt))
            delay = jitter() * capped
            if on_retry is not None:
                on_retry(attempt + 1, delay, exc)
            sleep(delay)

    raise RetryExhausted(
        f"gave up after {max_attempts} attempts; last error: {error_code(last_exc)}"
    ) from last_exc
