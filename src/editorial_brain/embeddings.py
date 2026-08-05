"""Bedrock embeddings (FR3), behind an interface that hides which model is in use.

ADR-002 picks Titan Text Embeddings V2 provisionally and keeps Cohere Embed English v3 as a live
fallback pending the S0-13 retrieval-quality measurement. Both families are implemented here so
switching is a config change, not a rewrite — which is the whole point of writing the ADR as
provisional.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Protocol, Sequence

from .retry import is_retryable, retry_call

log = logging.getLogger(__name__)

# Cohere distinguishes document vectors from query vectors; Titan does not. Getting this backwards
# silently degrades retrieval instead of failing, so it is threaded through explicitly.
INPUT_TYPE_DOCUMENT = "search_document"
INPUT_TYPE_QUERY = "search_query"


class EmbeddingError(Exception):
    """Raised when a model returns a response we cannot interpret."""


class Embedder(Protocol):
    """What ingest needs from an embedding provider. Tests supply a fake implementing this."""

    dim: int

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class BedrockEmbedder:
    """Embeds text via Bedrock, with bounded batching and throttle-aware retries."""

    def __init__(
        self,
        model_id: str,
        dim: int,
        client: Any = None,
        *,
        batch_size: int = 16,
        region: str | None = None,
        max_attempts: int = 6,
        base_delay: float = 0.5,
        max_delay: float = 20.0,
    ) -> None:
        self.model_id = model_id
        self.dim = dim
        self.batch_size = max(1, batch_size)
        self._max_attempts = max_attempts
        self._base_delay = base_delay
        self._max_delay = max_delay
        self._client = client
        self._region = region

    @property
    def client(self) -> Any:
        # boto3 is imported lazily so this module imports cleanly without the AWS SDK — the parser,
        # chunker and retry tests all import through here.
        if self._client is None:
            import boto3  # noqa: PLC0415

            kwargs = {"region_name": self._region} if self._region else {}
            self._client = boto3.client("bedrock-runtime", **kwargs)
        return self._client

    # --- model-family adapters ---------------------------------------------

    @property
    def _is_cohere(self) -> bool:
        return self.model_id.startswith("cohere.")

    def _invoke(self, body: dict[str, Any]) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            response = self.client.invoke_model(
                modelId=self.model_id,
                contentType="application/json",
                accept="application/json",
                body=json.dumps(body),
            )
            return json.loads(response["body"].read())

        return retry_call(
            call,
            max_attempts=self._max_attempts,
            base_delay=self._base_delay,
            max_delay=self._max_delay,
            retryable=is_retryable,
            on_retry=lambda attempt, delay, exc: log.warning(
                "bedrock retry", extra={"attempt": attempt, "delay_s": round(delay, 3), "error": str(exc)}
            ),
        )

    def _check_dim(self, vector: list[float]) -> list[float]:
        if len(vector) != self.dim:
            raise EmbeddingError(
                f"{self.model_id} returned a {len(vector)}-dimensional vector but EMBED_DIM is "
                f"{self.dim}. The schema's VECTOR(n) width must match the model (ADR-002)."
            )
        return vector

    def _embed_batch(self, texts: Sequence[str], input_type: str) -> list[list[float]]:
        if not texts:
            return []

        if self._is_cohere:
            payload = self._invoke({"texts": list(texts), "input_type": input_type})
            vectors = payload.get("embeddings")
            if not isinstance(vectors, list) or len(vectors) != len(texts):
                raise EmbeddingError(
                    f"cohere returned {len(vectors) if isinstance(vectors, list) else 'no'} "
                    f"embeddings for {len(texts)} inputs"
                )
            return [self._check_dim(list(v)) for v in vectors]

        # Titan embeds one input per call — the batch bound still governs how many calls we make
        # before yielding, which is what keeps burst pressure on Bedrock predictable.
        out: list[list[float]] = []
        for text in texts:
            payload = self._invoke(
                {"inputText": text, "dimensions": self.dim, "normalize": True}
            )
            vector = payload.get("embedding")
            if not isinstance(vector, list):
                raise EmbeddingError(f"{self.model_id} response had no 'embedding' array")
            out.append(self._check_dim(list(vector)))
        return out

    # --- public API ---------------------------------------------------------

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed corpus text for storage. Order of results matches order of inputs."""
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            vectors.extend(self._embed_batch(batch, INPUT_TYPE_DOCUMENT))
            log.info(
                "embedded batch",
                extra={"model": self.model_id, "done": len(vectors), "total": len(texts)},
            )
        return vectors

    def embed_query(self, text: str) -> list[float]:
        """Embed a search query. For Cohere this uses a different input type than documents."""
        return self._embed_batch([text], INPUT_TYPE_QUERY)[0]
