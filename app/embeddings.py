"""Embeddings client: Gemini `gemini-embedding-001` (ADR-0003).

Everything else depends on the `Embedder` protocol, so tests use `tests.fakes.FakeEmbedder`
and the provider can change without touching callers.

Vectors are L2-normalised here: gemini-embedding-001 only normalises its full 3072-dim
output, and Google's docs say smaller dimensions (we use 768) must be normalised manually.
"""

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal, Protocol

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

EmbeddingTask = Literal["query", "document"]

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
_TASK_TYPES: dict[EmbeddingTask, str] = {
    "query": "RETRIEVAL_QUERY",  # questions (search, verified-answer match, grouping)
    "document": "RETRIEVAL_DOCUMENT",  # document chunks at ingestion
}
_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


class Embedder(Protocol):
    async def embed(self, texts: Sequence[str], task: EmbeddingTask) -> list[list[float]]:
        """One unit-length vector per text, in the same order."""
        ...


class EmbeddingError(Exception):
    """The provider failed or returned something unusable (never contains the API key)."""


def normalise(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0 or not math.isfinite(norm):
        raise EmbeddingError("provider returned a zero or non-finite vector")
    return [v / norm for v in vector]


def _retry_delay(response: httpx.Response) -> float | None:
    """Delay the provider asked for: Retry-After header, or Google's RetryInfo retryDelay."""
    header = response.headers.get("retry-after")
    if header is not None:
        try:
            return float(header)
        except ValueError:
            pass
    try:
        details = response.json()["error"]["details"]
    except (ValueError, KeyError, TypeError):
        return None
    for detail in details if isinstance(details, list) else []:
        delay = detail.get("retryDelay") if isinstance(detail, dict) else None
        if isinstance(delay, str) and delay.endswith("s"):
            try:
                return float(delay[:-1])
            except ValueError:
                return None
    return None


def _error_message(response: httpx.Response) -> str:
    try:
        message = response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        message = response.reason_phrase
    return f"HTTP {response.status_code}: {message}"


class GeminiEmbedder:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        api_key: str,
        model: str,
        dim: int,
        batch_size: int = 100,
        max_retries: int = 4,
        base_delay: float = 1.0,
        max_delay: float = 30.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        base_url: str = GEMINI_BASE_URL,
    ) -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY is required for embeddings")
        self._http = http
        self._api_key = api_key
        self._model = model
        self._dim = dim
        self._batch_size = batch_size
        self._max_retries = max_retries
        self._base_delay = base_delay
        self._max_delay = max_delay
        self._sleep = sleep
        self._url = f"{base_url}/models/{model}:batchEmbedContents"

    async def embed(self, texts: Sequence[str], task: EmbeddingTask) -> list[list[float]]:
        if any(not t.strip() for t in texts):
            raise ValueError("cannot embed blank text")
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            vectors.extend(await self._embed_batch(texts[start : start + self._batch_size], task))
        return vectors

    def _request_body(self, texts: Sequence[str], task: EmbeddingTask) -> dict[str, Any]:
        return {
            "requests": [
                {
                    "model": f"models/{self._model}",
                    "content": {"parts": [{"text": text}]},
                    "taskType": _TASK_TYPES[task],
                    "outputDimensionality": self._dim,
                }
                for text in texts
            ]
        }

    async def _embed_batch(self, texts: Sequence[str], task: EmbeddingTask) -> list[list[float]]:
        body = self._request_body(texts, task)
        response = await self._post_with_retry(body)
        try:
            items = response.json()["embeddings"]
            raw = [item["values"] for item in items]
        except (ValueError, KeyError, TypeError) as exc:
            raise EmbeddingError("unexpected response shape from embeddings API") from exc
        if len(raw) != len(texts):
            raise EmbeddingError(f"asked for {len(texts)} embeddings, got {len(raw)}")
        for values in raw:
            if len(values) != self._dim:
                raise EmbeddingError(
                    f"expected {self._dim} dimensions, got {len(values)} (check EMBEDDING_DIM)"
                )
        return [normalise([float(v) for v in values]) for values in raw]

    async def _post_with_retry(self, body: dict[str, Any]) -> httpx.Response:
        headers = {"x-goog-api-key": self._api_key}
        attempt = 0
        while True:
            try:
                response = await self._http.post(self._url, json=body, headers=headers)
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise EmbeddingError(
                        f"embeddings API unreachable: {type(exc).__name__}"
                    ) from exc
                delay = None
            else:
                if response.is_success:
                    return response
                if response.status_code not in _RETRYABLE_STATUS or attempt >= self._max_retries:
                    raise EmbeddingError(_error_message(response))
                delay = _retry_delay(response)
            backoff = min(
                self._max_delay, delay if delay is not None else self._base_delay * 2**attempt
            )
            attempt += 1
            logger.warning(
                "embeddings request failed, retrying",
                extra={"attempt": attempt, "delay_s": backoff},
            )
            await self._sleep(backoff)


def create_embedder(settings: Settings, http: httpx.AsyncClient) -> Embedder:
    if settings.gemini_api_key is None:
        raise ValueError("GEMINI_API_KEY is not set")
    return GeminiEmbedder(
        http,
        api_key=settings.gemini_api_key.get_secret_value(),
        model=settings.embedding_model,
        dim=settings.embedding_dim,
    )
