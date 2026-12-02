"""Check the LLM setup with real API calls (uses the LLM settings and keys from .env).

Usage: python scripts/check_llm.py

For the primary provider and, if set, the fallback provider: asks for a JSON answer, then
makes one tool call round trip with the `answer` tool offered too, as the answer pipeline does
(the final reply may come as text or as an `answer` call). Prints what each returned. Never
run in CI.
"""

import asyncio
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run as a plain script

from app.config import Settings
from app.llm import LLM, FallbackLLM, LLMError, Message, Tool, create_llm
from app.pipeline.generate import ANSWER_TOOL, ANSWER_TOOL_DEFINITION, final_reply

SYSTEM = (
    'Reply ONLY with a JSON object {"answer": string, "confidence": integer 0-100}. '
    "Use the get_price tool for prices; never guess a price."
)
TOOL = Tool(
    "get_price",
    "Current price of a trek in USD",
    {"type": "object", "properties": {"trek": {"type": "string"}}, "required": ["trek"]},
)


async def check(name: str, llm: LLM) -> bool:
    try:
        start = time.monotonic()
        plain = await llm.chat(
            [Message("system", SYSTEM), Message("user", "Reply with the answer 'ok'.")]
        )
        json.loads(plain.content)
        print(f"{name}: JSON answer OK in {time.monotonic() - start:.1f} s ({plain.model})")

        question = [Message("system", SYSTEM), Message("user", "How much is the ABC trek?")]
        tools = [TOOL, ANSWER_TOOL_DEFINITION]
        first = await llm.chat(question, tools)
        if not [c for c in first.tool_calls if c.name != ANSWER_TOOL]:
            print(f"{name}: no tool call; answered {final_reply(first)[:80]!r}")
            return False
        results = [
            Message(
                "tool",
                json.dumps({"trek": "abc", "price_usd": 950}),
                tool_call_id=c.id,
                name=c.name,
            )
            for c in first.tool_calls
        ]
        final = await llm.chat(
            [*question, Message("assistant", first.content, first.tool_calls), *results], tools
        )
        reply = final_reply(final)
        json.loads(reply)
        print(f"{name}: tool round trip OK ({final.model}): {reply[:100]}")
        return True
    except (LLMError, ValueError) as exc:
        print(f"{name}: FAILED: {exc}", file=sys.stderr)
        return False


async def run(settings: Settings | None = None) -> int:
    settings = settings or Settings()
    async with httpx.AsyncClient() as http:
        try:
            llm = create_llm(settings, http)
        except ValueError as exc:
            print(f"LLM settings incomplete: {exc}", file=sys.stderr)
            return 2
        if isinstance(llm, FallbackLLM):
            results = [await check("primary", llm.primary), await check("fallback", llm.fallback)]
        else:
            results = [await check("primary", llm)]
            print("No LLM_FALLBACK_PROVIDER set (optional).")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
