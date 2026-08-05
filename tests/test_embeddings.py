"""Bedrock embedder tests (S0-11/S0-12, FR3) against a fake bedrock-runtime client."""

from __future__ import annotations

import io
import json

import pytest
from editorial_brain.embeddings import BedrockEmbedder, EmbeddingError
from editorial_brain.retry import RetryExhausted

DIM = 4


class FakeBody:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode()

    def read(self) -> bytes:
        return self._raw


class FakeBedrock:
    """Minimal bedrock-runtime stand-in. Records requests; can be told to fail first."""

    def __init__(self, family: str = "titan", dim: int = DIM, fail_times: int = 0, fail_code: str = "ThrottlingException"):
        self.family = family
        self.dim = dim
        self.fail_times = fail_times
        self.fail_code = fail_code
        self.requests: list[dict] = []

    def invoke_model(self, modelId, contentType, accept, body):  # noqa: N803 - boto3 casing
        payload = json.loads(body)
        self.requests.append(payload)

        if self.fail_times > 0:
            self.fail_times -= 1
            raise _Throttled(self.fail_code)

        if self.family == "cohere":
            n = len(payload["texts"])
            return {"body": FakeBody({"embeddings": [[0.1] * self.dim for _ in range(n)]})}
        return {"body": FakeBody({"embedding": [0.1] * self.dim})}


class _Throttled(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


def _embedder(client, model_id="amazon.titan-embed-text-v2:0", **kw):
    return BedrockEmbedder(model_id=model_id, dim=DIM, client=client, base_delay=0, max_delay=0, **kw)


def test_titan_embeds_each_text():
    client = FakeBedrock("titan")
    vectors = _embedder(client).embed_documents(["one", "two", "three"])
    assert len(vectors) == 3
    assert all(len(v) == DIM for v in vectors)
    assert len(client.requests) == 3, "Titan takes one input per call"
    assert client.requests[0]["inputText"] == "one"


def test_titan_requests_the_configured_dimension():
    client = FakeBedrock("titan")
    _embedder(client).embed_documents(["x"])
    assert client.requests[0]["dimensions"] == DIM
    assert client.requests[0]["normalize"] is True


def test_cohere_batches_into_one_call():
    client = FakeBedrock("cohere")
    vectors = _embedder(client, model_id="cohere.embed-english-v3").embed_documents(["a", "b", "c"])
    assert len(vectors) == 3
    assert len(client.requests) == 1
    assert client.requests[0]["texts"] == ["a", "b", "c"]


def test_cohere_marks_documents_and_queries_differently():
    """Getting this backwards degrades retrieval silently, so it is asserted explicitly."""
    client = FakeBedrock("cohere")
    emb = _embedder(client, model_id="cohere.embed-english-v3")
    emb.embed_documents(["stored text"])
    emb.embed_query("a question")
    assert client.requests[0]["input_type"] == "search_document"
    assert client.requests[1]["input_type"] == "search_query"


def test_batch_size_bounds_the_request(monkeypatch):
    client = FakeBedrock("cohere")
    emb = _embedder(client, model_id="cohere.embed-english-v3", batch_size=2)
    emb.embed_documents(["a", "b", "c", "d", "e"])
    assert [len(r["texts"]) for r in client.requests] == [2, 2, 1]


def test_order_is_preserved_across_batches():
    client = FakeBedrock("cohere")
    emb = _embedder(client, model_id="cohere.embed-english-v3", batch_size=2)
    vectors = emb.embed_documents(["a", "b", "c"])
    assert len(vectors) == 3
    sent = [t for r in client.requests for t in r["texts"]]
    assert sent == ["a", "b", "c"]


def test_throttling_is_retried():
    client = FakeBedrock("titan", fail_times=2)
    vectors = _embedder(client).embed_documents(["x"])
    assert len(vectors) == 1


def test_persistent_throttling_eventually_raises():
    client = FakeBedrock("titan", fail_times=99)
    with pytest.raises(RetryExhausted):
        _embedder(client, max_attempts=3).embed_documents(["x"])


def test_access_denied_is_not_retried():
    client = FakeBedrock("titan", fail_times=99, fail_code="AccessDeniedException")
    with pytest.raises(_Throttled):
        _embedder(client).embed_documents(["x"])


def test_dimension_mismatch_is_caught_loudly():
    """A model returning the wrong width must fail, not write unusable vectors."""
    client = FakeBedrock("titan", dim=DIM + 5)
    with pytest.raises(EmbeddingError, match="EMBED_DIM"):
        _embedder(client).embed_documents(["x"])


def test_malformed_response_is_an_error():
    class Broken(FakeBedrock):
        def invoke_model(self, **kw):
            return {"body": FakeBody({"unexpected": "shape"})}

    with pytest.raises(EmbeddingError):
        _embedder(Broken()).embed_documents(["x"])


def test_cohere_short_response_is_an_error():
    class ShortCohere(FakeBedrock):
        def invoke_model(self, **kw):
            return {"body": FakeBody({"embeddings": [[0.1] * DIM]})}  # one vector for two inputs

    with pytest.raises(EmbeddingError):
        _embedder(ShortCohere("cohere"), model_id="cohere.embed-english-v3").embed_documents(["a", "b"])


def test_empty_input_makes_no_calls():
    client = FakeBedrock("titan")
    assert _embedder(client).embed_documents([]) == []
    assert client.requests == []
