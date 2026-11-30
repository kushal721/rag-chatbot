"""Gemini embeddings client (respx-mocked; never calls the real API) and FakeEmbedder."""

import json
import math

import httpx
import pytest
import respx

from app.config import Settings
from app.embeddings import (
    EmbeddingError,
    GeminiEmbedder,
    create_embedder,
    normalise,
)
from tests.fakes import FakeEmbedder, cosine

URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:batchEmbedContents"
KEY = "test-key-not-real"
DIM = 4


def ok(n: int, *, dim: int = DIM, value: float = 2.0) -> httpx.Response:
    return httpx.Response(200, json={"embeddings": [{"values": [value] * dim} for _ in range(n)]})


def echo_batch(request: httpx.Request) -> httpx.Response:
    """One vector per text: [len(text), 1, 0, 0], so v[0] / v[1] identifies the text."""
    texts = [r["content"]["parts"][0]["text"] for r in json.loads(request.content)["requests"]]
    embeddings = [{"values": [float(len(text)), 1.0, 0.0, 0.0]} for text in texts]
    return httpx.Response(200, json={"embeddings": embeddings})


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
async def http() -> httpx.AsyncClient:
    async with httpx.AsyncClient() as client:
        yield client  # type: ignore[misc]


def embedder(http: httpx.AsyncClient, sleeps: Sleeps | None = None, **kw: object) -> GeminiEmbedder:
    return GeminiEmbedder(
        http, api_key=KEY, model="gemini-embedding-001", dim=DIM,
        sleep=sleeps or Sleeps(), **kw,  # type: ignore[arg-type]
    )  # fmt: skip


# --- Request and response ------------------------------------------------------------------


@respx.mock
async def test_request_shape_and_auth(http: httpx.AsyncClient) -> None:
    route = respx.post(URL).mock(return_value=ok(2))
    await embedder(http).embed(["How high is ABC?", "Packing list"], "query")
    request = route.calls.last.request
    assert request.headers["x-goog-api-key"] == KEY
    assert KEY not in str(request.url)  # key never in the URL (logs, proxies)
    body = json.loads(request.content)
    assert body == {
        "requests": [
            {"model": "models/gemini-embedding-001", "content": {"parts": [{"text": t}]},
             "taskType": "RETRIEVAL_QUERY", "outputDimensionality": DIM}
            for t in ["How high is ABC?", "Packing list"]
        ]
    }  # fmt: skip


@respx.mock
async def test_document_task_type(http: httpx.AsyncClient) -> None:
    route = respx.post(URL).mock(return_value=ok(1))
    await embedder(http).embed(["Day 1: Kathmandu to Pokhara"], "document")
    assert (
        json.loads(route.calls.last.request.content)["requests"][0]["taskType"]
        == "RETRIEVAL_DOCUMENT"
    )


@respx.mock
async def test_vectors_are_normalised(http: httpx.AsyncClient) -> None:
    respx.post(URL).mock(return_value=ok(1, value=3.0))
    [vector] = await embedder(http).embed(["x"], "query")
    assert math.isclose(math.sqrt(sum(v * v for v in vector)), 1.0)
    assert vector == [0.5] * DIM


@respx.mock
async def test_batches_and_keeps_order(http: httpx.AsyncClient) -> None:
    route = respx.post(URL).mock(side_effect=echo_batch)
    texts = ["a" * (i + 1) for i in range(7)]  # lengths 1..7 identify each text
    vectors = await embedder(http, batch_size=3).embed(texts, "document")
    assert [len(json.loads(c.request.content)["requests"]) for c in route.calls] == [3, 3, 1]
    assert [round(v[0] / v[1]) for v in vectors] == [1, 2, 3, 4, 5, 6, 7]


@respx.mock
async def test_empty_input_makes_no_call(http: httpx.AsyncClient) -> None:
    route = respx.post(URL).mock(return_value=ok(0))
    assert await embedder(http).embed([], "query") == []
    assert not route.called


async def test_blank_text_rejected(http: httpx.AsyncClient) -> None:
    with pytest.raises(ValueError, match="blank"):
        await embedder(http).embed(["ok", "   "], "query")


# --- Retries --------------------------------------------------------------------------------


@respx.mock
async def test_retries_429_using_retry_delay_from_body(http: httpx.AsyncClient) -> None:
    retry_info = {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"}
    error = {"code": 429, "message": "Resource exhausted", "details": [retry_info]}
    limited = httpx.Response(429, json={"error": error})
    route = respx.post(URL).mock(side_effect=[limited, ok(1)])
    sleeps = Sleeps()
    assert len(await embedder(http, sleeps).embed(["x"], "query")) == 1
    assert route.call_count == 2
    assert sleeps.calls == [7.0]


@respx.mock
async def test_retries_429_using_retry_after_header(http: httpx.AsyncClient) -> None:
    respx.post(URL).mock(side_effect=[httpx.Response(429, headers={"Retry-After": "3"}), ok(1)])
    sleeps = Sleeps()
    await embedder(http, sleeps).embed(["x"], "query")
    assert sleeps.calls == [3.0]


@respx.mock
@pytest.mark.parametrize(
    "limited",
    [
        httpx.Response(429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}),
        httpx.Response(429, json={"error": {"details": [{"retryDelay": "soon"}]}}),
        httpx.Response(429, json={"error": {"details": [{"retryDelay": "xs"}]}}),
        httpx.Response(429, json={"error": {"details": "not-a-list"}}),
    ],
)
async def test_unusable_retry_hint_falls_back_to_backoff(
    http: httpx.AsyncClient, limited: httpx.Response
) -> None:
    respx.post(URL).mock(side_effect=[limited, ok(1)])
    sleeps = Sleeps()
    await embedder(http, sleeps).embed(["x"], "query")
    assert sleeps.calls == [1.0]


@respx.mock
async def test_retry_info_found_among_other_details(http: httpx.AsyncClient) -> None:
    details = [{"@type": "QuotaFailure"}, "junk", {"retryDelay": "2.5s"}]
    respx.post(URL).mock(
        side_effect=[httpx.Response(429, json={"error": {"details": details}}), ok(1)]
    )
    sleeps = Sleeps()
    await embedder(http, sleeps).embed(["x"], "query")
    assert sleeps.calls == [2.5]


@respx.mock
async def test_exponential_backoff_when_no_hint(http: httpx.AsyncClient) -> None:
    respx.post(URL).mock(side_effect=[httpx.Response(503), httpx.Response(502),
                                      httpx.Response(500), ok(1)])  # fmt: skip
    sleeps = Sleeps()
    await embedder(http, sleeps).embed(["x"], "query")
    assert sleeps.calls == [1.0, 2.0, 4.0]


@respx.mock
async def test_delay_is_capped(http: httpx.AsyncClient) -> None:
    respx.post(URL).mock(side_effect=[httpx.Response(429, headers={"Retry-After": "600"}), ok(1)])
    sleeps = Sleeps()
    await embedder(http, sleeps, max_delay=30.0).embed(["x"], "query")
    assert sleeps.calls == [30.0]


@respx.mock
async def test_retries_transport_errors(http: httpx.AsyncClient) -> None:
    respx.post(URL).mock(side_effect=[httpx.ConnectTimeout("slow"), ok(1)])
    assert len(await embedder(http).embed(["x"], "query")) == 1


@respx.mock
async def test_gives_up_after_max_retries(http: httpx.AsyncClient) -> None:
    route = respx.post(URL).mock(return_value=httpx.Response(429))
    sleeps = Sleeps()
    with pytest.raises(EmbeddingError, match="429"):
        await embedder(http, sleeps, max_retries=2).embed(["x"], "query")
    assert route.call_count == 3
    assert len(sleeps.calls) == 2


@respx.mock
async def test_gives_up_on_persistent_transport_error(http: httpx.AsyncClient) -> None:
    respx.post(URL).mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(EmbeddingError, match="unreachable"):
        await embedder(http, max_retries=1).embed(["x"], "query")


@respx.mock
async def test_client_error_not_retried(http: httpx.AsyncClient) -> None:
    route = respx.post(URL).mock(
        return_value=httpx.Response(400, json={"error": {"message": "API key not valid"}})
    )
    with pytest.raises(EmbeddingError, match="HTTP 400: API key not valid") as exc:
        await embedder(http).embed(["x"], "query")
    assert route.call_count == 1
    assert KEY not in str(exc.value)


# --- Bad responses -------------------------------------------------------------------------


@respx.mock
@pytest.mark.parametrize(
    ("response", "match"),
    [
        (ok(1, dim=3), "expected 4 dimensions"),
        (ok(2), "asked for 1 embeddings, got 2"),
        (httpx.Response(200, json={"oops": []}), "unexpected response"),
        (httpx.Response(200, text="not json"), "unexpected response"),
        (ok(1, value=0.0), "zero"),
    ],
)
async def test_bad_responses(http: httpx.AsyncClient, response: httpx.Response, match: str) -> None:
    respx.post(URL).mock(return_value=response)
    with pytest.raises(EmbeddingError, match=match):
        await embedder(http).embed(["x"], "query")


@respx.mock
async def test_error_without_json_body(http: httpx.AsyncClient) -> None:
    respx.post(URL).mock(return_value=httpx.Response(403, text="<html>forbidden</html>"))
    with pytest.raises(EmbeddingError, match="HTTP 403: Forbidden"):
        await embedder(http).embed(["x"], "query")


def test_normalise_rejects_nan() -> None:
    with pytest.raises(EmbeddingError):
        normalise([float("nan"), 1.0])


# --- Factory -------------------------------------------------------------------------------


def test_create_embedder_needs_key(http: httpx.AsyncClient) -> None:
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        create_embedder(Settings(_env_file=None), http)  # type: ignore[call-arg]


def test_create_embedder_uses_settings(http: httpx.AsyncClient) -> None:
    settings = Settings(_env_file=None, gemini_api_key=KEY, embedding_dim=768)  # type: ignore[call-arg]
    assert isinstance(create_embedder(settings, http), GeminiEmbedder)


def test_constructor_rejects_empty_key(http: httpx.AsyncClient) -> None:
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        GeminiEmbedder(http, api_key="", model="m", dim=DIM)


# --- FakeEmbedder --------------------------------------------------------------------------


async def test_fake_is_deterministic_and_unit_length() -> None:
    fake = FakeEmbedder()
    [a] = await fake.embed(["How high is Annapurna Base Camp?"], "query")
    [b] = await FakeEmbedder().embed(["How high is Annapurna Base Camp?"], "document")
    assert a == b
    assert len(a) == 768
    assert math.isclose(cosine(a, a), 1.0)


async def test_fake_similar_texts_are_closer() -> None:
    fake = FakeEmbedder()
    q, near, far = await fake.embed(
        ["How high is Annapurna Base Camp?", "Annapurna Base Camp altitude", "Refund policy"],
        "query",
    )
    assert cosine(q, near) > cosine(q, far)


async def test_fake_records_calls_and_rejects_blank() -> None:
    fake = FakeEmbedder(dim=8)
    await fake.embed(["a"], "document")
    assert fake.calls == [(["a"], "document")]
    with pytest.raises(ValueError, match="blank"):
        await fake.embed([""], "query")


async def test_fake_handles_text_without_words() -> None:
    [v] = await FakeEmbedder(dim=8).embed(["?!"], "query")
    assert math.isclose(cosine(v, v), 1.0)
