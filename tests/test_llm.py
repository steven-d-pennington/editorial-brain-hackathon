"""Bedrock Claude wrapper tests (S1-03, FR9)."""

from __future__ import annotations

import json

import pytest
from editorial_brain.llm import BedrockLLM, LLMError, extract_json, prompt_hash
from editorial_brain.retry import RetryExhausted


class FakeBody:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode()

    def read(self) -> bytes:
        return self._raw


class FakeBedrock:
    def __init__(self, text: str = '{"ok": true}', fail_times: int = 0, fail_code: str = "ThrottlingException",
                 input_tokens: int = 120, output_tokens: int = 30):
        self.text = text
        self.fail_times = fail_times
        self.fail_code = fail_code
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.requests: list[dict] = []

    def invoke_model(self, modelId, contentType, accept, body):  # noqa: N803
        self.requests.append(json.loads(body))
        if self.fail_times > 0:
            self.fail_times -= 1
            raise _Err(self.fail_code)
        return {
            "body": FakeBody(
                {
                    "content": [{"type": "text", "text": self.text}],
                    "usage": {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens},
                    "stop_reason": "end_turn",
                }
            )
        }


class _Err(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


def _llm(client, **kw):
    kw.setdefault("base_delay", 0)
    kw.setdefault("max_delay", 0)
    return BedrockLLM("test-model", client=client, **kw)


# --- JSON extraction --------------------------------------------------------


def test_extracts_a_bare_object():
    assert extract_json('{"a": 1}') == {"a": 1}


def test_extracts_a_bare_array():
    assert extract_json('[{"a": 1}, {"b": 2}]') == [{"a": 1}, {"b": 2}]


def test_strips_code_fences_and_preamble():
    text = 'Here you go:\n```json\n[{"claim_text": "x"}]\n```\nHope that helps!'
    assert extract_json(text) == [{"claim_text": "x"}]


def test_braces_inside_strings_do_not_terminate_the_scan():
    """The case that breaks naive extraction — and the case this codebase hits, since claims are prose."""
    text = '[{"claim_text": "The config had a } in it, oddly"}]'
    assert extract_json(text)[0]["claim_text"] == "The config had a } in it, oddly"


def test_escaped_quotes_inside_strings_are_handled():
    text = r'{"reason": "the show said \"August 2026\" previously"}'
    assert "August 2026" in extract_json(text)["reason"]


def test_nested_structures_survive():
    payload = {"a": [{"b": {"c": [1, 2, 3]}}]}
    assert extract_json(f"noise {json.dumps(payload)} more noise") == payload


def test_trailing_commentary_is_ignored():
    assert extract_json('[1, 2]\n\nLet me know if you need more.') == [1, 2]


@pytest.mark.parametrize("bad", ["", "   ", "no json at all", "[unterminated", '{"a": '])
def test_unusable_responses_raise(bad):
    with pytest.raises(LLMError):
        extract_json(bad)


def test_malformed_json_reports_clearly():
    with pytest.raises(LLMError, match="malformed"):
        extract_json('{"a": 1,,}')


# --- prompt hashing ---------------------------------------------------------


def test_prompt_hash_is_stable_and_short():
    assert prompt_hash("abc") == prompt_hash("abc")
    assert len(prompt_hash("abc")) == 16


def test_prompt_hash_differs_for_different_prompts():
    assert prompt_hash("abc") != prompt_hash("abd")


# --- invocation -------------------------------------------------------------


def test_request_uses_the_anthropic_messages_shape():
    client = FakeBedrock(text="hello")
    _llm(client).complete("say hi", system="be brief")
    req = client.requests[0]
    assert req["anthropic_version"] == "bedrock-2023-05-31"
    assert req["system"] == "be brief"
    assert req["messages"][0]["content"][0]["text"] == "say hi"
    assert req["temperature"] == 0.0
    assert "thinking" not in req


def test_system_prompt_is_omitted_when_absent():
    client = FakeBedrock(text="hi")
    _llm(client).complete("x")
    assert "system" not in client.requests[0]


def test_usage_and_latency_are_reported():
    clock = iter([100.0, 100.25])
    llm = _llm(FakeBedrock(text="hi"), clock=lambda: next(clock))
    response = llm.complete("x")
    assert response.input_tokens == 120
    assert response.output_tokens == 30
    assert response.latency_ms == pytest.approx(250.0)


def test_complete_json_parses_the_response():
    payload, response = _llm(FakeBedrock(text='```json\n{"verdict": "consistent"}\n```')).complete_json("x")
    assert payload == {"verdict": "consistent"}
    assert response.model == "test-model"


def test_empty_completion_is_an_error():
    with pytest.raises(LLMError, match="no text"):
        _llm(FakeBedrock(text="   ")).complete("x")


def test_throttling_is_retried():
    client = FakeBedrock(text="ok", fail_times=2)
    response = _llm(client).complete("x")
    assert response.text == "ok"
    assert response.retry_count == 2
    assert response.reasoning_mode == "standard"


def test_access_denied_is_not_retried():
    client = FakeBedrock(fail_times=99, fail_code="AccessDeniedException")
    with pytest.raises(_Err):
        _llm(client).complete("x")
    assert len(client.requests) == 1


# --- audit (FR9) ------------------------------------------------------------


def test_successful_call_is_audited():
    records = []
    llm = _llm(FakeBedrock(text="hi"), audit=records.append)
    llm.complete("the prompt", action="claim_extraction")

    assert len(records) == 1
    record = records[0]
    assert record["action"] == "claim_extraction"
    assert record["model"] == "test-model"
    assert record["input_tokens"] == 120
    assert record["output_tokens"] == 30
    assert record["outcome"] == "ok"
    assert record["latency_ms"] is not None
    assert record["retry_count"] == 0
    assert record["reasoning_mode"] == "standard"


def test_audit_records_the_prompt_hash_not_the_prompt():
    """Prompts carry unpublished script text; the audit table is the wrong place for it."""
    records = []
    _llm(FakeBedrock(text="hi"), audit=records.append).complete("secret draft content")
    serialized = json.dumps(records[0])
    assert "secret draft content" not in serialized
    assert records[0]["prompt_hash"] == prompt_hash("secret draft content")


def test_failed_call_is_audited_then_raised():
    records = []
    llm = _llm(FakeBedrock(fail_times=99), audit=records.append, max_attempts=2)
    with pytest.raises(RetryExhausted):
        llm.complete("x", action="contradiction_adjudication")
    assert len(records) == 1
    assert records[0]["outcome"] == "error"
    assert records[0]["action"] == "contradiction_adjudication"


def test_audit_is_optional():
    _llm(FakeBedrock(text="hi")).complete("x")  # must not raise without an audit sink
