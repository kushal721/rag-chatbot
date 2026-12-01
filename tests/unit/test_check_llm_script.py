"""scripts/check_llm.py (respx-mocked; never calls the real APIs)."""

import httpx
import pytest
import respx

from app.config import Settings
from scripts.check_llm import run

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/gm:generateContent"


def settings(**kw: object) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[arg-type]


def groq_message(message: dict[str, object]) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": message}]})


ANSWER = groq_message({"content": '{"answer": "ok", "confidence": 100}'})
CALL = groq_message(
    {
        "content": None,
        "tool_calls": [
            {"id": "c1", "function": {"name": "get_price", "arguments": '{"trek": "abc"}'}}
        ],
    }
)


async def test_missing_settings(capsys: pytest.CaptureFixture[str]) -> None:
    assert await run(settings(llm_model="m")) == 2
    assert "GROQ_API_KEY is not set" in capsys.readouterr().err


@respx.mock
async def test_primary_only(capsys: pytest.CaptureFixture[str]) -> None:
    respx.post(GROQ_URL).mock(side_effect=[ANSWER, CALL, ANSWER])
    assert await run(settings(groq_api_key="k", llm_model="m")) == 0
    out = capsys.readouterr().out
    assert "primary: JSON answer OK" in out
    assert "primary: tool round trip OK (groq:m)" in out
    assert "No LLM_FALLBACK_PROVIDER set" in out


@respx.mock
async def test_with_fallback_reports_each(capsys: pytest.CaptureFixture[str]) -> None:
    respx.post(GROQ_URL).mock(side_effect=[ANSWER, ANSWER])  # answers without calling the tool
    respx.post(GEMINI_URL).mock(return_value=httpx.Response(401, json={}))
    code = await run(
        settings(
            groq_api_key="k",
            gemini_api_key="g",
            llm_model="m",
            llm_fallback_provider="gemini",
            llm_fallback_model="gm",
        )
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "primary: no tool call" in captured.out
    assert "fallback: FAILED: gemini: HTTP 401" in captured.err
