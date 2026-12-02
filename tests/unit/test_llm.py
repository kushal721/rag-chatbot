"""app/llm.py: Groq and Gemini over respx, retries, typed errors, fallback. No network."""

import json
from typing import Any

import httpx
import pytest
import respx

from app.config import Settings
from app.llm import (
    GEMINI_SKIP_SIGNATURE,
    RETRY_DELAY_S,
    FallbackLLM,
    GeminiLLM,
    GroqLLM,
    LLMAuthError,
    LLMBadGenerationError,
    LLMRateLimitError,
    LLMRequestError,
    LLMResponseError,
    LLMUnavailableError,
    Message,
    Tool,
    ToolCall,
    create_llm,
)
from tests.fakes import FakeLLM

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-test:generateContent"
PRICE_TOOL = Tool(
    "get_price",
    "Current price of a trek",
    {"type": "object", "properties": {"trek": {"type": "string"}}, "required": ["trek"]},
)
MESSAGES = [Message("system", "Answer as JSON."), Message("user", "How high is ABC?")]
ANSWER = '{"answer": "4,130 m", "confidence": 100}'


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
def sleeps() -> Sleeps:
    return Sleeps()


@pytest.fixture
async def http() -> Any:
    async with httpx.AsyncClient() as client:
        yield client


def groq(http: httpx.AsyncClient, sleeps: Sleeps, **kw: Any) -> GroqLLM:
    return GroqLLM(
        http,
        api_key="gsk-test",
        model="groq-test",
        temperature=0.1,
        timeout_s=5,
        sleep=sleeps,
        **kw,
    )


def gemini(http: httpx.AsyncClient, sleeps: Sleeps) -> GeminiLLM:
    return GeminiLLM(
        http, api_key="g-test", model="gemini-test", temperature=0.1, timeout_s=5, sleep=sleeps
    )


def groq_reply(content: str | None = ANSWER, tool_calls: list[Any] | None = None) -> httpx.Response:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return httpx.Response(200, json={"choices": [{"message": message}]})


def gemini_reply(*parts: dict[str, Any], finish: str = "STOP") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {"content": {"role": "model", "parts": list(parts)}, "finishReason": finish}
            ]
        },
    )


def sent(route: respx.Route, i: int = -1) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(route.calls[i].request.content)
    return body


# --- Groq -----------------------------------------------------------------------------------


@respx.mock
async def test_groq_json_answer(http: httpx.AsyncClient, sleeps: Sleeps) -> None:
    route = respx.post(GROQ_URL).mock(return_value=groq_reply())
    response = await groq(http, sleeps).chat(MESSAGES)
    assert response.content == ANSWER
    assert response.tool_calls == ()
    assert response.model == "groq:groq-test"
    body = sent(route)
    assert body["model"] == "groq-test"
    assert body["temperature"] == 0.1
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"] == [
        {"role": "system", "content": "Answer as JSON."},
        {"role": "user", "content": "How high is ABC?"},
    ]
    assert route.calls[0].request.headers["authorization"] == "Bearer gsk-test"


@respx.mock
async def test_groq_without_json_mode(http: httpx.AsyncClient, sleeps: Sleeps) -> None:
    route = respx.post(GROQ_URL).mock(return_value=groq_reply("plain"))
    await groq(http, sleeps).chat(MESSAGES, json=False)
    assert "response_format" not in sent(route)


@respx.mock
async def test_groq_tools_drop_json_mode_and_parse_calls(
    http: httpx.AsyncClient, sleeps: Sleeps
) -> None:
    call = {
        "id": "c1",
        "type": "function",
        "function": {"name": "get_price", "arguments": '{"trek": "abc"}'},
    }
    route = respx.post(GROQ_URL).mock(return_value=groq_reply(None, [call]))
    response = await groq(http, sleeps).chat(MESSAGES, [PRICE_TOOL])
    assert response.content == ""
    assert response.tool_calls == (ToolCall("c1", "get_price", {"trek": "abc"}),)
    body = sent(route)
    assert "response_format" not in body  # Groq rejects JSON mode with tools
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "get_price",
                "description": "Current price of a trek",
                "parameters": PRICE_TOOL.parameters,
            },
        }
    ]


@respx.mock
async def test_groq_sends_tool_round_trip(http: httpx.AsyncClient, sleeps: Sleeps) -> None:
    route = respx.post(GROQ_URL).mock(return_value=groq_reply())
    conversation = [
        *MESSAGES,
        Message("assistant", "", (ToolCall("c1", "get_price", {"trek": "abc"}),)),
        Message("tool", '{"price_usd": 950}', tool_call_id="c1", name="get_price"),
    ]
    await groq(http, sleeps).chat(conversation, [PRICE_TOOL])
    assert sent(route)["messages"][2:] == [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "get_price", "arguments": '{"trek": "abc"}'},
                }
            ],
        },
        {"role": "tool", "content": '{"price_usd": 950}', "tool_call_id": "c1"},
    ]


@respx.mock
@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": [{"message": {"content": None}}]}),
        httpx.Response(200, text="not json"),
        groq_reply(None, [{"id": "c", "function": {"name": "x", "arguments": "[1]"}}]),
        groq_reply(None, [{"id": "c", "function": {"name": "x", "arguments": "{bad"}}]),
    ],
)
async def test_groq_bad_responses(
    http: httpx.AsyncClient, sleeps: Sleeps, reply: httpx.Response
) -> None:
    respx.post(GROQ_URL).mock(return_value=reply)
    with pytest.raises(LLMResponseError) as info:
        await groq(http, sleeps).chat(MESSAGES)
    assert info.value.provider == "groq"
    assert sleeps.calls == []  # bad content isn't retried here


# --- Retries and error types ----------------------------------------------------------------


@respx.mock
@pytest.mark.parametrize("status", [429, 500, 503])
async def test_retries_once_after_2s(http: httpx.AsyncClient, sleeps: Sleeps, status: int) -> None:
    route = respx.post(GROQ_URL).mock(
        side_effect=[httpx.Response(status, json={"error": {"message": "busy"}}), groq_reply()]
    )
    response = await groq(http, sleeps).chat(MESSAGES)
    assert response.content == ANSWER
    assert route.call_count == 2
    assert sleeps.calls == [RETRY_DELAY_S]


@respx.mock
@pytest.mark.parametrize(
    ("status", "error"),
    [(429, LLMRateLimitError), (502, LLMUnavailableError)],
)
async def test_gives_up_after_one_retry(
    http: httpx.AsyncClient, sleeps: Sleeps, status: int, error: type[Exception]
) -> None:
    route = respx.post(GROQ_URL).mock(
        return_value=httpx.Response(status, json={"error": {"message": "quota exceeded"}})
    )
    with pytest.raises(error, match="quota exceeded"):
        await groq(http, sleeps).chat(MESSAGES)
    assert route.call_count == 2


@respx.mock
@pytest.mark.parametrize(
    ("status", "error"),
    [(401, LLMAuthError), (403, LLMAuthError), (400, LLMRequestError), (404, LLMRequestError)],
)
async def test_client_errors_not_retried(
    http: httpx.AsyncClient, sleeps: Sleeps, status: int, error: type[Exception]
) -> None:
    route = respx.post(GROQ_URL).mock(return_value=httpx.Response(status, text="nope"))
    with pytest.raises(error, match=f"HTTP {status}"):
        await groq(http, sleeps).chat(MESSAGES)
    assert route.call_count == 1
    assert sleeps.calls == []


def tool_use_failed() -> httpx.Response:
    return httpx.Response(
        400,
        json={
            "error": {
                "message": "tool call validation failed: attempted to call tool 'answer' which was "
                "not in request.tools",
                "type": "invalid_request_error",
                "code": "tool_use_failed",
                "failed_generation": '{"name": "answer"}',
            }
        },
    )


@respx.mock
async def test_bad_tool_generation_retried(http: httpx.AsyncClient, sleeps: Sleeps) -> None:
    # Groq rejects a reply that calls an unknown tool; that's the model's output, not our
    # request, and a second try usually succeeds.
    route = respx.post(GROQ_URL).mock(side_effect=[tool_use_failed(), groq_reply()])
    assert (await groq(http, sleeps).chat(MESSAGES, [PRICE_TOOL])).content == ANSWER
    assert route.call_count == 2
    assert sleeps.calls == [2.0]


@respx.mock
async def test_bad_tool_generation_twice(http: httpx.AsyncClient, sleeps: Sleeps) -> None:
    respx.post(GROQ_URL).mock(side_effect=[tool_use_failed(), tool_use_failed()])
    with pytest.raises(LLMBadGenerationError, match="tool call validation failed") as exc:
        await groq(http, sleeps).chat(MESSAGES, [PRICE_TOOL])
    assert isinstance(exc.value, LLMResponseError)


@respx.mock
async def test_timeout_and_network_errors(http: httpx.AsyncClient, sleeps: Sleeps) -> None:
    respx.post(GROQ_URL).mock(side_effect=[httpx.ReadTimeout("slow"), groq_reply()])
    assert (await groq(http, sleeps).chat(MESSAGES)).content == ANSWER

    respx.post(GROQ_URL).mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(LLMUnavailableError, match="network error: ConnectError"):
        await groq(http, sleeps).chat(MESSAGES)

    respx.post(GROQ_URL).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(LLMUnavailableError, match="timed out after 5 s"):
        await groq(http, sleeps).chat(MESSAGES)


@respx.mock
async def test_request_uses_timeout(http: httpx.AsyncClient, sleeps: Sleeps) -> None:
    route = respx.post(GROQ_URL).mock(return_value=groq_reply())
    await groq(http, sleeps).chat(MESSAGES)
    assert route.calls[0].request.extensions["timeout"]["read"] == 5


def test_constructor_needs_key_and_model(http: httpx.AsyncClient, sleeps: Sleeps) -> None:
    with pytest.raises(ValueError, match="API key"):
        GroqLLM(http, api_key="", model="m", temperature=0, timeout_s=1)
    with pytest.raises(ValueError, match="LLM_MODEL"):
        GeminiLLM(http, api_key="k", model="", temperature=0, timeout_s=1)


# --- Gemini ---------------------------------------------------------------------------------


@respx.mock
async def test_gemini_json_answer(http: httpx.AsyncClient, sleeps: Sleeps) -> None:
    route = respx.post(GEMINI_URL).mock(
        return_value=gemini_reply({"text": "thinking...", "thought": True}, {"text": ANSWER})
    )
    response = await gemini(http, sleeps).chat(MESSAGES)
    assert response.content == ANSWER  # thought parts dropped
    assert response.model == "gemini:gemini-test"
    body = sent(route)
    assert body["systemInstruction"] == {"parts": [{"text": "Answer as JSON."}]}
    assert body["contents"] == [{"role": "user", "parts": [{"text": "How high is ABC?"}]}]
    assert body["generationConfig"] == {"temperature": 0.1, "responseMimeType": "application/json"}
    assert "tools" not in body
    assert route.calls[0].request.headers["x-goog-api-key"] == "g-test"


@respx.mock
async def test_gemini_tool_calls_keep_signature(http: httpx.AsyncClient, sleeps: Sleeps) -> None:
    route = respx.post(GEMINI_URL).mock(
        return_value=gemini_reply(
            {
                "functionCall": {"name": "get_price", "args": {"trek": "abc"}, "id": "g1"},
                "thoughtSignature": "SIG",
            },
            {"functionCall": {"name": "get_price", "args": {"trek": "ebc"}}},
        )
    )
    response = await gemini(http, sleeps).chat(MESSAGES, [PRICE_TOOL])
    assert response.tool_calls == (
        ToolCall("g1", "get_price", {"trek": "abc"}, signature="SIG"),
        ToolCall("call_1", "get_price", {"trek": "ebc"}),
    )
    body = sent(route)
    assert body["tools"] == [
        {
            "functionDeclarations": [
                {
                    "name": "get_price",
                    "description": "Current price of a trek",
                    "parameters": PRICE_TOOL.parameters,
                }
            ]
        }
    ]
    assert body["generationConfig"]["responseMimeType"] == "application/json"


async def test_gemini_schema_translated_to_openapi_subset(
    http: httpx.AsyncClient, sleeps: Sleeps
) -> None:
    # Tool schemas are standard JSON Schema (what Groq validates against); Gemini takes the
    # OpenAPI subset: no type lists (nullable instead) and no additionalProperties.
    tool = Tool(
        "answer",
        "Final reply",
        {
            "type": "object",
            "properties": {
                "q": {"type": ["string", "null"], "description": "or null"},
                "tags": {"type": "array", "items": {"type": ["integer", "null"]}},
                "extra": {"type": "object", "properties": {"a": {"type": "string"}}},
            },
            "required": ["q"],
            "additionalProperties": False,
        },
    )
    body = gemini(http, sleeps).request_body(MESSAGES, [tool], True)
    [declaration] = body["tools"][0]["functionDeclarations"]
    assert declaration["parameters"] == {
        "type": "object",
        "properties": {
            "q": {"type": "string", "nullable": True, "description": "or null"},
            "tags": {"type": "array", "items": {"type": "integer", "nullable": True}},
            "extra": {"type": "object", "properties": {"a": {"type": "string"}}},
        },
        "required": ["q"],
    }
    assert tool.parameters["properties"]["q"]["type"] == ["string", "null"]  # not mutated


async def test_gemini_tool_without_arguments_omits_parameters(
    http: httpx.AsyncClient, sleeps: Sleeps
) -> None:
    # Gemini rejects an OBJECT schema with no properties.
    no_args = Tool("list_things", "List things", {"type": "object", "properties": {}})
    body = gemini(http, sleeps).request_body(MESSAGES, [no_args], True)
    assert body["tools"][0]["functionDeclarations"] == [
        {"name": "list_things", "description": "List things"}
    ]


@respx.mock
async def test_gemini_sends_tool_round_trip(http: httpx.AsyncClient, sleeps: Sleeps) -> None:
    route = respx.post(GEMINI_URL).mock(return_value=gemini_reply({"text": ANSWER}))
    conversation = [
        *MESSAGES,
        Message(
            "assistant",
            "Checking.",
            (
                ToolCall("g1", "get_price", {"trek": "abc"}, signature="SIG"),
                ToolCall("c2", "get_price", {"trek": "ebc"}),  # from Groq: no signature
            ),
        ),
        Message("tool", '{"price_usd": 950}', tool_call_id="g1", name="get_price"),
        Message("tool", "sold out", tool_call_id="c2", name="get_price"),
    ]
    await gemini(http, sleeps).chat(conversation, [PRICE_TOOL])
    assert sent(route)["contents"][1:] == [
        {
            "role": "model",
            "parts": [
                {"text": "Checking."},
                {
                    "functionCall": {"name": "get_price", "args": {"trek": "abc"}},
                    "thoughtSignature": "SIG",
                },
                {
                    "functionCall": {"name": "get_price", "args": {"trek": "ebc"}},
                    "thoughtSignature": GEMINI_SKIP_SIGNATURE,
                },
            ],
        },
        {
            "role": "user",
            "parts": [  # consecutive tool results merged into one turn
                {"functionResponse": {"name": "get_price", "response": {"price_usd": 950}}},
                {"functionResponse": {"name": "get_price", "response": {"result": "sold out"}}},
            ],
        },
    ]


@respx.mock
async def test_gemini_merges_consecutive_user_turns(
    http: httpx.AsyncClient, sleeps: Sleeps
) -> None:
    route = respx.post(GEMINI_URL).mock(return_value=gemini_reply({"text": ANSWER}))
    await gemini(http, sleeps).chat(
        [Message("user", "SOURCES ..."), Message("user", "Q")], json=False
    )
    body = sent(route)
    assert body["contents"] == [{"role": "user", "parts": [{"text": "SOURCES ..."}, {"text": "Q"}]}]
    assert "systemInstruction" not in body
    assert "responseMimeType" not in body["generationConfig"]


@respx.mock
@pytest.mark.parametrize(
    ("reply", "match"),
    [
        (httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}}), "SAFETY"),
        (httpx.Response(200, json={}), "no candidates"),
        (gemini_reply(finish="MAX_TOKENS"), "MAX_TOKENS"),
        (
            httpx.Response(
                200, json={"candidates": [{"content": {"parts": [{"functionCall": {}}]}}]}
            ),
            "unexpected response shape",
        ),
        (httpx.Response(200, json={"candidates": "x"}), "unexpected response shape"),
    ],
)
async def test_gemini_bad_responses(
    http: httpx.AsyncClient, sleeps: Sleeps, reply: httpx.Response, match: str
) -> None:
    respx.post(GEMINI_URL).mock(return_value=reply)
    with pytest.raises(LLMResponseError, match=match):
        await gemini(http, sleeps).chat(MESSAGES)


@respx.mock
async def test_gemini_503_retried(http: httpx.AsyncClient, sleeps: Sleeps) -> None:
    busy = httpx.Response(503, json={"error": {"code": 503, "message": "high demand"}})
    respx.post(GEMINI_URL).mock(side_effect=[busy, gemini_reply({"text": ANSWER})])
    assert (await gemini(http, sleeps).chat(MESSAGES)).content == ANSWER
    assert sleeps.calls == [RETRY_DELAY_S]


# --- Fallback -------------------------------------------------------------------------------


@respx.mock
async def test_fallback_used_when_primary_fails(http: httpx.AsyncClient, sleeps: Sleeps) -> None:
    groq_route = respx.post(GROQ_URL).mock(return_value=httpx.Response(429, json={}))
    gemini_route = respx.post(GEMINI_URL).mock(return_value=gemini_reply({"text": ANSWER}))
    llm = FallbackLLM(groq(http, sleeps), gemini(http, sleeps))
    response = await llm.chat(MESSAGES, [PRICE_TOOL])
    assert response.model == "gemini:gemini-test"
    assert groq_route.call_count == 2  # retried once first
    assert gemini_route.call_count == 1
    assert "tools" in sent(gemini_route)  # same call, tools included


@respx.mock
async def test_fallback_not_used_when_primary_works(
    http: httpx.AsyncClient, sleeps: Sleeps
) -> None:
    respx.post(GROQ_URL).mock(return_value=groq_reply())
    gemini_route = respx.post(GEMINI_URL)
    response = await FallbackLLM(groq(http, sleeps), gemini(http, sleeps)).chat(MESSAGES)
    assert response.model == "groq:groq-test"
    assert gemini_route.call_count == 0


@respx.mock
async def test_fallback_on_any_error_type(http: httpx.AsyncClient, sleeps: Sleeps) -> None:
    respx.post(GROQ_URL).mock(return_value=httpx.Response(401, text="bad key"))
    respx.post(GEMINI_URL).mock(return_value=gemini_reply({"text": ANSWER}))
    response = await FallbackLLM(groq(http, sleeps), gemini(http, sleeps)).chat(MESSAGES)
    assert response.model == "gemini:gemini-test"


@respx.mock
async def test_both_fail_raises_fallback_error(http: httpx.AsyncClient, sleeps: Sleeps) -> None:
    respx.post(GROQ_URL).mock(return_value=httpx.Response(401, text="bad key"))
    respx.post(GEMINI_URL).mock(return_value=httpx.Response(503, json={}))
    with pytest.raises(LLMUnavailableError) as info:
        await FallbackLLM(groq(http, sleeps), gemini(http, sleeps)).chat(MESSAGES)
    assert info.value.provider == "gemini"
    assert isinstance(info.value.__cause__, LLMAuthError)


# --- Factory --------------------------------------------------------------------------------


def settings(**kw: object) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[arg-type]


async def test_create_llm(http: httpx.AsyncClient) -> None:
    single = create_llm(settings(groq_api_key="k", llm_model="m"), http)
    assert isinstance(single, GroqLLM)

    both = create_llm(
        settings(
            groq_api_key="k",
            gemini_api_key="g",
            llm_model="m",
            llm_fallback_provider="gemini",
            llm_fallback_model="gm",
        ),
        http,
    )
    assert isinstance(both, FallbackLLM)
    assert isinstance(both.primary, GroqLLM) and isinstance(both.fallback, GeminiLLM)

    gemini_first = create_llm(
        settings(gemini_api_key="g", llm_provider="gemini", llm_model="gm"), http
    )
    assert isinstance(gemini_first, GeminiLLM)


async def test_create_llm_missing_settings(http: httpx.AsyncClient) -> None:
    with pytest.raises(ValueError, match="GROQ_API_KEY is not set"):
        create_llm(settings(llm_model="m"), http)
    with pytest.raises(ValueError, match="GEMINI_API_KEY is not set"):
        create_llm(settings(groq_api_key="k", llm_model="m", llm_fallback_provider="gemini"), http)
    with pytest.raises(ValueError, match="LLM_MODEL"):
        create_llm(
            settings(
                groq_api_key="k", gemini_api_key="g", llm_model="m", llm_fallback_provider="gemini"
            ),
            http,
        )


async def test_fake_llm_scripts_replies_and_works_as_fallback() -> None:
    primary = FakeLLM(LLMRateLimitError("groq", "quota"), model="groq:x")
    backup = FakeLLM(ANSWER, model="gemini:y")
    response = await FallbackLLM(primary, backup).chat(MESSAGES, [PRICE_TOOL], json=False)
    assert (response.content, response.model) == (ANSWER, "gemini:y")
    assert backup.calls == [(MESSAGES, [PRICE_TOOL], False)]
    with pytest.raises(AssertionError, match="no scripted reply"):
        await backup.chat(MESSAGES)
