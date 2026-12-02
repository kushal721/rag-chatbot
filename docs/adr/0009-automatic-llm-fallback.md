# 0009. Automatic fallback to a second LLM provider

Date: 2026-12-01 · Status: Accepted

## Context
ADR-0002 put the LLM behind one module with Groq as the default and Gemini as an alternative, but switching was manual: a config change and a restart. Free tiers fail often and without warning. While building the client (#11), Gemini returned 503 "high demand" and then 429 for several minutes on every model, and a Groq model rejected valid tool requests. With one provider, each such failure becomes an `error` outcome and the customer sees "try again later", even though the other provider is working.

## Decision
- `LLM_FALLBACK_PROVIDER` (empty, `groq` or `gemini`) and `LLM_FALLBACK_MODEL` configure an optional second provider. It must differ from `LLM_PROVIDER`.
- `app/llm.py` wraps both in `FallbackLLM`. Each `chat()` call tries the primary first. The primary retries once after 2 s on 429, 5xx, timeout or network errors (architecture §5). If it still fails, for **any** `LLMError` (also auth, rejected request or unusable response), the same call goes to the fallback, which gets one retry of its own. If both fail, the fallback's error is raised with the primary's as its cause, and the pipeline returns the `error` outcome as before.
- Fallback is per call, so a tool loop can continue on the other provider. Messages and tool calls are provider-neutral. For Gemini, a tool call that came from Groq has no thought signature, so it is sent with Google's documented skip marker.
- `LLMResponse.model` names the provider and model that answered (`groq:openai/gpt-oss-120b`), and that is what `question_log.model` stores.

## Consequences
- Free-tier outages and quota limits on one provider no longer reach the customer while the other works.
- Two models can rate their confidence differently. The confidence gate and safety checks apply equally to both. The evaluation (FR-18) can be run per provider and per model, and the log shows which model produced each answer.
- Worst-case latency grows (primary try, 2 s wait, retry, then the fallback). `LLM_TIMEOUT_SECONDS` (default 30) bounds each request.
- With Gemini as the fallback, answers and embeddings share one Gemini quota during a Groq outage.
- Production needs the fallback provider's key and `LLM_FALLBACK_MODEL` when a fallback is configured; the server refuses to start without them.

## Alternatives considered
- Manual switching only (ADR-0002 as written): simplest, but every outage needs someone to edit config.
- Health-check based routing (mark a provider down for N minutes): fewer wasted calls in a long outage, but needs shared state across workers. Can be added later inside `FallbackLLM` without changing callers.
- Falling back only on 429/5xx: a misconfigured or rejected primary (bad key, model removed) would still take the bot down, and those are exactly the failures free tiers produce when models are retired.
