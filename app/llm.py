"""LLM client behind one interface: Groq and Gemini, with an optional fallback (ADR-0002, 0009).

`chat(messages, tools, json=True)` takes provider-neutral messages and returns text and/or tool
calls. Each provider retries once after 2 s on a rate limit, server error, timeout or network
error (docs/architecture.md section 5). `FallbackLLM` then sends the same call to the fallback
provider when the primary fails for any reason. The caller validates the answer JSON itself:
Groq can't combine JSON mode with tools, so with tools present it relies on the prompt.
"""

import asyncio
import json as jsonlib
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
RETRY_DELAY_S = 2.0
# Gemini requires the thought signature it attached to each of its own function calls. A call
# that came from another provider (after a fallback mid-conversation) has none; this value is
# Google's documented marker for such injected calls.
GEMINI_SKIP_SIGNATURE = "skip_thought_signature_validator"

Provider = Literal["groq", "gemini"]
Role = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    signature: str | None = None  # Gemini thought signature, sent back unchanged


@dataclass(frozen=True)
class Message:
    role: Role
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()  # assistant messages that called tools
    tool_call_id: str | None = None  # tool messages: the call this result answers
    name: str | None = None  # tool messages: the tool's name (Gemini needs it)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON schema of the arguments object


@dataclass(frozen=True)
class LLMResponse:
    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    model: str = ""  # "provider:model" of the provider that answered (question_log.model)


class LLM(Protocol):
    async def chat(
        self, messages: Sequence[Message], tools: Sequence[Tool] = (), *, json: bool = True
    ) -> LLMResponse: ...


# --- Errors ---------------------------------------------------------------------------------


class LLMError(Exception):
    """Base class; `provider` is "groq" or "gemini" and `message` is safe to log."""

    retryable = False

    def __init__(self, provider: str, message: str) -> None:
        super().__init__(provider, message)
        self.provider = provider
        self.message = message

    def __str__(self) -> str:
        return f"{self.provider}: {self.message}"


class LLMRateLimitError(LLMError):
    """HTTP 429: quota or rate limit."""

    retryable = True


class LLMUnavailableError(LLMError):
    """HTTP 5xx, timeout or network error."""

    retryable = True


class LLMAuthError(LLMError):
    """HTTP 401/403: missing, invalid or unauthorised key."""


class LLMRequestError(LLMError):
    """Other HTTP 4xx: the request was rejected (bad model name, schema, ...)."""


class LLMResponseError(LLMError):
    """The provider answered, but not with usable content (shape, blocked, empty)."""


class LLMBadGenerationError(LLMResponseError):
    """The provider rejected the model's own output (Groq `tool_use_failed`: the model called
    a tool that wasn't offered, or garbled its name). A second try usually succeeds."""

    retryable = True


def _error_detail(response: httpx.Response) -> str:
    try:
        error = response.json().get("error", {})
        detail = str(error.get("message", "")) if isinstance(error, dict) else str(error)
    except (ValueError, AttributeError):
        detail = ""
    return f"HTTP {response.status_code}" + (f": {detail[:200]}" if detail else "")


def _error_code(response: httpx.Response) -> str:
    try:
        error = response.json().get("error", {})
        return str(error.get("code", "")) if isinstance(error, dict) else ""
    except (ValueError, AttributeError):
        return ""


def _http_error(provider: str, response: httpx.Response) -> LLMError:
    detail = _error_detail(response)
    status = response.status_code
    if status == 400 and _error_code(response) == "tool_use_failed":
        return LLMBadGenerationError(provider, detail)
    if status == 429:
        return LLMRateLimitError(provider, detail)
    if status >= 500:
        return LLMUnavailableError(provider, detail)
    if status in (401, 403):
        return LLMAuthError(provider, detail)
    return LLMRequestError(provider, detail)


# --- Shared HTTP with one retry -------------------------------------------------------------


class _HttpProvider:
    provider: Provider

    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        api_key: str,
        model: str,
        temperature: float,
        timeout_s: float,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not api_key:
            raise ValueError(f"API key for {self.provider} is required")
        if not model:
            raise ValueError(f"model for {self.provider} is required (LLM_MODEL)")
        self._http = http
        self._api_key = api_key
        self._model = model
        self._temperature = temperature
        self._timeout_s = timeout_s
        self._sleep = sleep

    @property
    def model_id(self) -> str:
        return f"{self.provider}:{self._model}"

    async def _post(self, url: str, body: dict[str, Any], headers: dict[str, str]) -> Any:
        for attempt in (1, 2):
            try:
                response = await self._http.post(
                    url, json=body, headers=headers, timeout=self._timeout_s
                )
            except httpx.TimeoutException:
                error: LLMError = LLMUnavailableError(
                    self.provider, f"timed out after {self._timeout_s:g} s"
                )
            except httpx.TransportError as exc:
                error = LLMUnavailableError(self.provider, f"network error: {type(exc).__name__}")
            else:
                if response.is_success:
                    try:
                        return response.json()
                    except ValueError:
                        raise LLMResponseError(self.provider, "response is not JSON") from None
                error = _http_error(self.provider, response)
            if not error.retryable or attempt == 2:
                raise error
            logger.warning(
                "LLM request failed, retrying",
                extra={"provider": self.provider, "error": error.message},
            )
            await self._sleep(RETRY_DELAY_S)
        raise AssertionError("unreachable")  # pragma: no cover


# --- Groq (OpenAI-compatible) ---------------------------------------------------------------


class GroqLLM(_HttpProvider):
    provider: Provider = "groq"

    def __init__(self, *args: Any, base_url: str = GROQ_BASE_URL, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._url = f"{base_url}/chat/completions"

    def request_body(
        self, messages: Sequence[Message], tools: Sequence[Tool], json: bool
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self._model,
            "temperature": self._temperature,
            "messages": [_openai_message(m) for m in messages],
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ]
        elif json:  # Groq rejects JSON mode together with tools
            body["response_format"] = {"type": "json_object"}
        return body

    async def chat(
        self, messages: Sequence[Message], tools: Sequence[Tool] = (), *, json: bool = True
    ) -> LLMResponse:
        data = await self._post(
            self._url,
            self.request_body(messages, tools, json),
            {"Authorization": f"Bearer {self._api_key}"},
        )
        try:
            message = data["choices"][0]["message"]
            calls = tuple(
                ToolCall(
                    id=str(c["id"]),
                    name=str(c["function"]["name"]),
                    arguments=_arguments(c["function"].get("arguments")),
                )
                for c in message.get("tool_calls") or []
            )
            content = message.get("content") or ""
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LLMResponseError(self.provider, "unexpected response shape") from exc
        if not content and not calls:
            raise LLMResponseError(self.provider, "empty response")
        return LLMResponse(content=str(content), tool_calls=calls, model=self.model_id)


def _arguments(raw: object) -> dict[str, Any]:
    if raw in (None, ""):
        return {}
    value = jsonlib.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(value, dict):
        raise ValueError("tool arguments are not an object")
    return value


def _openai_message(m: Message) -> dict[str, Any]:
    out: dict[str, Any] = {"role": m.role, "content": m.content}
    if m.role == "assistant" and m.tool_calls:
        out["tool_calls"] = [
            {
                "id": c.id,
                "type": "function",
                "function": {"name": c.name, "arguments": jsonlib.dumps(c.arguments)},
            }
            for c in m.tool_calls
        ]
    if m.role == "tool":
        out["tool_call_id"] = m.tool_call_id
    return out


# --- Gemini ---------------------------------------------------------------------------------


def _gemini_schema(schema: Any) -> Any:
    """Standard JSON Schema → Gemini's OpenAPI subset: a type list with "null" becomes
    `nullable: true`, and `additionalProperties` (which Gemini rejects) is dropped."""
    if isinstance(schema, list):
        return [_gemini_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "additionalProperties":
            continue
        if key == "type" and isinstance(value, list):
            types = [t for t in value if t != "null"]
            out["type"] = types[0] if len(types) == 1 else types
            if len(types) < len(value):
                out["nullable"] = True
        elif key in ("properties",):
            out[key] = {name: _gemini_schema(sub) for name, sub in value.items()}
        else:
            out[key] = _gemini_schema(value)
    return out


def _gemini_function(tool: Tool) -> dict[str, Any]:
    declaration: dict[str, Any] = {"name": tool.name, "description": tool.description}
    # Gemini rejects an OBJECT schema without properties; a tool without arguments has none.
    if tool.parameters.get("properties"):
        declaration["parameters"] = _gemini_schema(tool.parameters)
    return declaration


class GeminiLLM(_HttpProvider):
    provider: Provider = "gemini"

    def __init__(self, *args: Any, base_url: str = GEMINI_BASE_URL, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._url = f"{base_url}/models/{self._model}:generateContent"

    def request_body(
        self, messages: Sequence[Message], tools: Sequence[Tool], json: bool
    ) -> dict[str, Any]:
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        contents: list[dict[str, Any]] = []
        for m in messages:
            if m.role == "system":
                continue
            role, parts = _gemini_parts(m)
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"].extend(parts)  # Gemini wants turns to alternate
            else:
                contents.append({"role": role, "parts": parts})
        config: dict[str, Any] = {"temperature": self._temperature}
        if json:
            config["responseMimeType"] = "application/json"
        body: dict[str, Any] = {"contents": contents, "generationConfig": config}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if tools:
            body["tools"] = [{"functionDeclarations": [_gemini_function(t) for t in tools]}]
        return body

    async def chat(
        self, messages: Sequence[Message], tools: Sequence[Tool] = (), *, json: bool = True
    ) -> LLMResponse:
        data = await self._post(
            self._url, self.request_body(messages, tools, json), {"x-goog-api-key": self._api_key}
        )
        try:
            candidates = data.get("candidates") or []
            if not candidates:
                reason = (data.get("promptFeedback") or {}).get("blockReason", "no candidates")
                raise LLMResponseError(self.provider, f"no answer ({reason})")
            candidate = candidates[0]
            parts = (candidate.get("content") or {}).get("parts") or []
            texts: list[str] = []
            calls: list[ToolCall] = []
            for i, part in enumerate(parts):
                if "functionCall" in part:
                    fc = part["functionCall"]
                    calls.append(
                        ToolCall(
                            id=str(fc.get("id") or f"call_{i}"),
                            name=str(fc["name"]),
                            arguments=_arguments(fc.get("args")),
                            signature=part.get("thoughtSignature"),
                        )
                    )
                elif "text" in part and not part.get("thought"):
                    texts.append(str(part["text"]))
        except LLMResponseError:
            raise
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise LLMResponseError(self.provider, "unexpected response shape") from exc
        content = "".join(texts)
        if not content and not calls:
            reason = candidate.get("finishReason", "empty")
            raise LLMResponseError(self.provider, f"empty response ({reason})")
        return LLMResponse(content=content, tool_calls=tuple(calls), model=self.model_id)


def _gemini_parts(m: Message) -> tuple[str, list[dict[str, Any]]]:
    if m.role == "user":
        return "user", [{"text": m.content}]
    if m.role == "assistant":
        parts: list[dict[str, Any]] = [{"text": m.content}] if m.content else []
        for c in m.tool_calls:
            parts.append(
                {
                    "functionCall": {"name": c.name, "args": c.arguments},
                    "thoughtSignature": c.signature or GEMINI_SKIP_SIGNATURE,
                }
            )
        return "model", parts
    # Tool result: Gemini wants a JSON object as the response.
    try:
        result = jsonlib.loads(m.content)
    except ValueError:
        result = m.content
    if not isinstance(result, dict):
        result = {"result": result}
    return "user", [{"functionResponse": {"name": m.name or "", "response": result}}]


# --- Fallback -------------------------------------------------------------------------------


class FallbackLLM:
    """Try `primary`; on any LLMError send the same call to `fallback` (ADR-0009)."""

    def __init__(self, primary: LLM, fallback: LLM) -> None:
        self.primary = primary
        self.fallback = fallback

    async def chat(
        self, messages: Sequence[Message], tools: Sequence[Tool] = (), *, json: bool = True
    ) -> LLMResponse:
        try:
            return await self.primary.chat(messages, tools, json=json)
        except LLMError as primary_error:
            logger.warning(
                "LLM primary failed, using fallback",
                extra={"provider": primary_error.provider, "error": primary_error.message},
            )
            try:
                return await self.fallback.chat(messages, tools, json=json)
            except LLMError as fallback_error:
                raise fallback_error from primary_error


def _provider(
    name: Provider, model: str, settings: Settings, http: httpx.AsyncClient
) -> GroqLLM | GeminiLLM:
    key = settings.groq_api_key if name == "groq" else settings.gemini_api_key
    if key is None:
        raise ValueError(f"{name.upper()}_API_KEY is not set")
    cls: type[GroqLLM | GeminiLLM] = GroqLLM if name == "groq" else GeminiLLM
    return cls(
        http,
        api_key=key.get_secret_value(),
        model=model,
        temperature=settings.llm_temperature,
        timeout_s=settings.llm_timeout_seconds,
    )


def create_llm(settings: Settings, http: httpx.AsyncClient) -> LLM:
    """The configured provider, wrapped in FallbackLLM when LLM_FALLBACK_PROVIDER is set."""
    primary = _provider(settings.llm_provider, settings.llm_model, settings, http)
    if settings.llm_fallback_provider is None:
        return primary
    fallback = _provider(
        settings.llm_fallback_provider, settings.llm_fallback_model, settings, http
    )
    return FallbackLLM(primary, fallback)
