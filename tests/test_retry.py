"""Retry/backoff tests (S0-12, PRD §9)."""

from __future__ import annotations

import pytest
from editorial_brain.retry import RetryExhausted, error_code, is_retryable, retry_call


class FakeClientError(Exception):
    """Shaped like botocore's ClientError, without the dependency."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


def _recorder():
    delays: list[float] = []
    return delays, delays.append


def test_returns_immediately_on_success():
    calls = []
    result = retry_call(lambda: (calls.append(1), "ok")[1], sleep=lambda _: None)
    assert result == "ok"
    assert len(calls) == 1


def test_retries_throttling_then_succeeds():
    attempts = {"n": 0}

    def flaky():
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise FakeClientError("ThrottlingException")
        return "recovered"

    delays, record = _recorder()
    assert retry_call(flaky, sleep=record, jitter=lambda: 1.0) == "recovered"
    assert attempts["n"] == 3
    assert len(delays) == 2


def test_backoff_grows_exponentially():
    delays, record = _recorder()

    def always_throttled():
        raise FakeClientError("ThrottlingException")

    with pytest.raises(RetryExhausted):
        retry_call(
            always_throttled,
            max_attempts=5,
            base_delay=1.0,
            max_delay=100.0,
            sleep=record,
            jitter=lambda: 1.0,  # jitter pinned to its max so the schedule is assertable
        )
    assert delays == [1.0, 2.0, 4.0, 8.0]


def test_backoff_is_capped():
    delays, record = _recorder()
    with pytest.raises(RetryExhausted):
        retry_call(
            lambda: (_ for _ in ()).throw(FakeClientError("ThrottlingException")),
            max_attempts=8,
            base_delay=1.0,
            max_delay=5.0,
            sleep=record,
            jitter=lambda: 1.0,
        )
    assert max(delays) <= 5.0


def test_jitter_is_applied_below_the_cap():
    """Full jitter means the delay is a fraction of the cap, not the cap itself."""
    delays, record = _recorder()
    with pytest.raises(RetryExhausted):
        retry_call(
            lambda: (_ for _ in ()).throw(FakeClientError("ThrottlingException")),
            max_attempts=4,
            base_delay=2.0,
            sleep=record,
            jitter=lambda: 0.25,
        )
    assert delays == [0.5, 1.0, 2.0]


def test_non_retryable_error_propagates_immediately():
    calls = {"n": 0}

    def denied():
        calls["n"] += 1
        raise FakeClientError("AccessDeniedException")

    with pytest.raises(FakeClientError):
        retry_call(denied, sleep=lambda _: None)
    assert calls["n"] == 1, "a permissions error must not be retried"


def test_exhaustion_chains_the_last_error():
    with pytest.raises(RetryExhausted) as exc:
        retry_call(
            lambda: (_ for _ in ()).throw(FakeClientError("ServiceUnavailableException")),
            max_attempts=2,
            sleep=lambda _: None,
        )
    assert isinstance(exc.value.__cause__, FakeClientError)
    assert "ServiceUnavailableException" in str(exc.value)


def test_on_retry_callback_receives_context():
    seen = []
    with pytest.raises(RetryExhausted):
        retry_call(
            lambda: (_ for _ in ()).throw(FakeClientError("ModelNotReadyException")),
            max_attempts=3,
            sleep=lambda _: None,
            jitter=lambda: 1.0,
            on_retry=lambda attempt, delay, exc: seen.append((attempt, delay)),
        )
    assert [a for a, _ in seen] == [1, 2]


@pytest.mark.parametrize(
    "code,expected",
    [
        ("ThrottlingException", True),
        ("TooManyRequestsException", True),
        ("ServiceUnavailableException", True),
        ("ModelNotReadyException", True),
        ("InternalServerException", True),
        ("AccessDeniedException", False),
        ("ValidationException", False),
        ("ResourceNotFoundException", False),
    ],
)
def test_retryable_classification(code, expected):
    assert is_retryable(FakeClientError(code)) is expected


def test_error_code_falls_back_to_class_name():
    assert error_code(ValueError("boom")) == "ValueError"


def test_max_attempts_must_be_positive():
    with pytest.raises(ValueError):
        retry_call(lambda: "x", max_attempts=0)
