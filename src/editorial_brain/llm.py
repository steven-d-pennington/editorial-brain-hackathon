"""Bedrock Claude wrapper — the single door every text-model call goes through (S1-03, FR9).

Two jobs beyond invoking the model:

1. **Audit.** FR9 requires every LLM call logged with timestamp, model, prompt hash, tokens,
   latency, and outcome. Doing that here rather than at each call site is what makes the guarantee
   true — a check that forgets to log cannot exist, because it has no other way to reach the model.

2. **Getting JSON out of a chatty model.** Models wrap JSON in code fences and preambles. Parsing
   that reliably is fiddly, easy to get subtly wrong, and needed by both claim extraction and
   contradiction adjudication, so it lives in one tested place.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from .retry import is_retryable, retry_call

log = logging.getLogger(__name__)

ANTHROPIC_VERSION = "bedrock-2023-05-31"


class LLMError(Exception):
    """Raised when a model response cannot be used."""


@dataclass(frozen=True)
class LLMResponse:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: float
    retry_count: int = 0
    reasoning_mode: str = "standard"


class LLM(Protocol):
    """What the checks need from a text model. Tests supply a scripted fake."""

    def complete(self, prompt: str, *, system: str | None = ..., max_tokens: int = ..., action: str = ...) -> LLMResponse: ...

    def complete_json(self, prompt: str, *, system: str | None = ..., max_tokens: int = ..., action: str = ...) -> tuple[Any, LLMResponse]: ...


def extract_json(text: str) -> Any:
    """Pull the first complete JSON value out of a model response.

    Handles ```json fences, leading prose, and trailing commentary. Scans with brace/bracket depth
    while respecting string literals and escapes, so a `}` inside a claim's text does not terminate
    the scan early — which is exactly the case that breaks naive regex extraction, and exactly the
    case this codebase hits, since claims are quoted prose.
    """
    if not text or not text.strip():
        raise LLMError("model returned an empty response")

    start = None
    for i, ch in enumerate(text):
        if ch in "[{":
            start = i
            break
    if start is None:
        raise LLMError(f"no JSON value found in response: {text[:200]!r}")

    opener = text[start]
    closer = "]" if opener == "[" else "}"
    depth = 0
    in_string = False
    escaped = False

    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                blob = text[start : i + 1]
                try:
                    return json.loads(blob)
                except json.JSONDecodeError as exc:
                    raise LLMError(f"malformed JSON in response: {exc}") from exc

    raise LLMError(f"unterminated JSON in response: {text[:200]!r}")


def prompt_hash(prompt: str) -> str:
    """Short stable digest of a prompt, for the audit trail.

    The audit log records the hash rather than the prompt itself: prompts contain draft script text,
    the archive is the owner's unpublished work, and an audit table is the wrong place for it. The
    hash still proves two runs used the same prompt.
    """
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16]


class BedrockLLM:
    """Invokes an Anthropic model on Bedrock, with retries and per-call auditing."""

    def __init__(
        self,
        model_id: str,
        client: Any = None,
        *,
        region: str | None = None,
        max_attempts: int = 6,
        base_delay: float = 0.5,
        max_delay: float = 20.0,
        temperature: float = 0.0,
        audit: Callable[[dict[str, Any]], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.model_id = model_id
        self.temperature = temperature
        self._client = client
        self._region = region
        self._max_attempts = max_attempts
        self._base_delay = base_delay
        self._max_delay = max_delay
        self._audit = audit
        self._clock = clock

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3  # noqa: PLC0415

            kwargs = {"region_name": self._region} if self._region else {}
            self._client = boto3.client("bedrock-runtime", **kwargs)
        return self._client

    def _record(
        self,
        action: str,
        prompt: str,
        response: LLMResponse | None,
        error: str | None,
        *,
        retry_count: int = 0,
    ) -> None:
        if self._audit is None:
            return
        self._audit(
            {
                "action": action,
                "model": self.model_id,
                "prompt_hash": prompt_hash(prompt),
                "input_tokens": response.input_tokens if response else 0,
                "output_tokens": response.output_tokens if response else 0,
                "latency_ms": round(response.latency_ms, 1) if response else None,
                "retry_count": response.retry_count if response else retry_count,
                "reasoning_mode": response.reasoning_mode if response else "standard",
                "outcome": "ok" if error is None else "error",
                "error": error,
            }
        )

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_tokens: int = 2048,
        action: str = "llm_call",
    ) -> LLMResponse:
        body: dict[str, Any] = {
            "anthropic_version": ANTHROPIC_VERSION,
            "max_tokens": max_tokens,
            "temperature": self.temperature,
            "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}]}],
        }
        if system:
            body["system"] = system

        started = self._clock()
        retry_count = 0

        def on_retry(attempt: int, delay: float, exc: BaseException) -> None:
            nonlocal retry_count
            retry_count += 1
            log.warning(
                "bedrock llm retry attempt=%s delay=%.2fs error=%s", attempt, delay, exc
            )

        def call() -> dict[str, Any]:
            raw = self.client.invoke_model(
                modelId=self.model_id,
                contentType="application/json",
                accept="application/json",
                body=json.dumps(body),
            )
            return json.loads(raw["body"].read())

        try:
            payload = retry_call(
                call,
                max_attempts=self._max_attempts,
                base_delay=self._base_delay,
                max_delay=self._max_delay,
                retryable=is_retryable,
                on_retry=on_retry,
            )
        except Exception as exc:  # noqa: BLE001 - audited then re-raised unchanged
            self._record(
                action,
                prompt,
                None,
                f"{type(exc).__name__}: {exc}",
                retry_count=retry_count,
            )
            raise

        latency_ms = (self._clock() - started) * 1000.0
        blocks = payload.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict))
        usage = payload.get("usage") or {}

        response = LLMResponse(
            text=text,
            model=self.model_id,
            input_tokens=int(usage.get("input_tokens", 0)),
            output_tokens=int(usage.get("output_tokens", 0)),
            latency_ms=latency_ms,
            retry_count=retry_count,
            reasoning_mode="standard",
        )
        self._record(action, prompt, response, None)

        if not text.strip():
            # A truncated or empty completion is a real failure mode worth naming, and the audit row
            # above already recorded that the call itself succeeded.
            raise LLMError(f"{self.model_id} returned no text (stop_reason={payload.get('stop_reason')!r})")

        return response

    def complete_json(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_tokens: int = 2048,
        action: str = "llm_call",
    ) -> tuple[Any, LLMResponse]:
        response = self.complete(prompt, system=system, max_tokens=max_tokens, action=action)
        return extract_json(response.text), response
