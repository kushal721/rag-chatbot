"""scripts/check_embeddings.py (respx-mocked; never calls the real API)."""

import httpx
import pytest
import respx

from app.config import Settings
from scripts.check_embeddings import run

URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:batchEmbedContents"


def settings(**kw: object) -> Settings:
    return Settings(_env_file=None, embedding_dim=2, **kw)  # type: ignore[arg-type]


async def test_missing_key(capsys: pytest.CaptureFixture[str]) -> None:
    assert await run(settings()) == 2
    assert "GEMINI_API_KEY is not set" in capsys.readouterr().err


@respx.mock
async def test_success_prints_similarities(capsys: pytest.CaptureFixture[str]) -> None:
    vectors = [[1.0, 0.0], [0.8, 0.6], [0.0, 1.0]]
    respx.post(URL).mock(
        return_value=httpx.Response(200, json={"embeddings": [{"values": v} for v in vectors]})
    )
    assert await run(settings(gemini_api_key="k")) == 0
    out = capsys.readouterr().out
    assert "2 dimensions" in out and "0.800" in out and "0.000" in out


@respx.mock
async def test_api_failure(capsys: pytest.CaptureFixture[str]) -> None:
    respx.post(URL).mock(return_value=httpx.Response(400, json={"error": {"message": "bad key"}}))
    assert await run(settings(gemini_api_key="k")) == 1
    assert "bad key" in capsys.readouterr().err
