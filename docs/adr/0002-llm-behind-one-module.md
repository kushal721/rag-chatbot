# 0002. LLM provider behind one module; Groq default, Gemini fallback

Date: 2026-11-28 · Status: Accepted

## Context
We need JSON output and tool calling on a free tier. Free-tier limits and model names change without notice, so being locked to one provider is risky.

## Decision
All LLM calls go through `app/llm.py` exposing `async def chat(messages, tools) -> LLMResponse`. Groq (OpenAI-compatible API, fast responses) is the default; Gemini is the second implementation. Provider and model come from `LLM_PROVIDER` and `LLM_MODEL`.

## Consequences
- Switching provider is a config change; the pipeline never imports a provider SDK.
- We use plain httpx calls rather than vendor SDKs to keep dependencies small and make mocking with respx easy.
- JSON reliability and self-rated confidence differ between models; the evaluation (FR-18) — especially LLM-only calibration — is how we compare them.
- Free-tier prompts may be used by providers: demo data must be fake (NFR-4).

## Alternatives considered
- OpenAI / Anthropic APIs — better tool use, but not free.
- Local models (Ollama) — free but can't run on Render's free instance.
- LangChain — adds a large dependency for a small loop we can write in ~80 lines.
