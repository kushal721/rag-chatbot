"""Step 4: prompt assembly, LLM call, live-data tool loop and JSON validation.

- The system prompt is the block between `PROMPT START` and `PROMPT END` in
  `docs/prompts/answer-prompt.md`, with `{business_name}`, `{business_description}`,
  `{today_local}` and `{timezone}` filled in. Other braces (the JSON example) are left alone.
- The user message is the SOURCES block (`D#`, `V#`, and `L#` for placeholders filled in
  context verified answers) followed by the question.
- Live-data tools are offered for up to `LLM_MAX_TOOL_ROUNDS` rounds; each returned row becomes
  an `L#` source. The call after the last round offers only the `answer` tool, so the LLM has
  to answer.
- The reply must be the JSON object the prompt asks for, as text or as the arguments of the
  `answer` tool (same schema). Invalid → one retry asking for valid JSON only → still invalid
  → `output is None` (outcome `fallback`, `invalid_llm_output`).
- Provider errors (`LLMError`) propagate; the pipeline turns them into outcome `error`.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.business import BusinessConfig
from app.livedata.tools import LiveSource, LiveTools, fact_ids
from app.llm import LLM, LLMResponse, Message, Tool
from app.pipeline.retrieval import DocumentSource

PROMPT_PATH = Path(__file__).resolve().parents[2] / "docs" / "prompts" / "answer-prompt.md"
PROMPT_FIELDS = ("business_name", "business_description", "today_local", "timezone")
RETRY_MESSAGE = (
    "Your last reply was not a valid JSON object in the required format ({problem}). "
    "Return ONLY the JSON object described in OUTPUT, nothing else."
)


class PromptError(Exception):
    pass


def extract_prompt(markdown: str) -> str:
    """The prompt text between the PROMPT START/END markers, without its code fence."""
    match = re.search(r"<!-- PROMPT START -->(.*?)<!-- PROMPT END -->", markdown, re.DOTALL)
    if match is None:
        raise PromptError("PROMPT START / PROMPT END markers not found")
    body = match.group(1).strip()
    body = re.sub(r"^```[a-z]*\n", "", body)
    body = re.sub(r"\n```$", "", body).strip()
    missing = [f for f in PROMPT_FIELDS if "{" + f + "}" not in body]
    if missing:
        raise PromptError(f"prompt is missing placeholders: {', '.join(missing)}")
    return body


@cache
def load_prompt(path: Path = PROMPT_PATH) -> str:
    """The prompt template, read once per process."""
    return extract_prompt(path.read_text(encoding="utf-8"))


def system_prompt(template: str, business: BusinessConfig, now: datetime) -> str:
    """Fill the prompt placeholders. `now` must already be in the business time zone."""
    values = {
        "business_name": business.name,
        "business_description": business.description,
        "today_local": f"{now:%A}, {now.day} {now:%B %Y}",
        "timezone": business.timezone,
    }
    for name, value in values.items():
        template = template.replace("{" + name + "}", value)
    return template


@dataclass(frozen=True)
class VerifiedContext:
    """A verified answer given to the LLM as a source; placeholders already filled (#15)."""

    id: str  # "V1", ...
    question: str
    answer: str


@dataclass(frozen=True)
class Context:
    documents: Sequence[DocumentSource] = ()
    verified: Sequence[VerifiedContext] = ()
    live: Sequence[LiveSource] = ()  # filled placeholders in `verified`

    def ids(self) -> list[str]:
        return [
            *(d.id for d in self.documents),
            *(v.id for v in self.verified),
            *(s.id for s in self.live),
        ]


def _quote(text: str) -> str:
    return '"' + " ".join(text.split()) + '"'


def _document_line(source: DocumentSource) -> str:
    hit = source.hit
    where = ""
    if hit.page_from is not None:
        to = hit.page_to if hit.page_to is not None else hit.page_from
        where = f" p.{hit.page_from}" if to == hit.page_from else f" pp.{hit.page_from}-{to}"
    section = f", section {_quote(hit.heading_path)}" if hit.heading_path else ""
    return f"[{source.id}] Document: {_quote(hit.title)}{where}{section} — {_quote(hit.text)}"


def _live_line(source: LiveSource, tz_date: str) -> str:
    origin = f" (filled placeholder in {source.filled_in})" if source.filled_in else ""
    values = "; ".join(
        f"{source.dataset} / {source.key} / {name} = {value}"
        for name, value in source.values.items()
    )
    return f"[{source.id}] Live data{origin} — {values}, updated {tz_date}"


def sources_message(question: str, context: Context, business: BusinessConfig) -> str:
    """The user message: SOURCES (prompt doc format) then QUESTION."""
    tz = ZoneInfo(business.timezone)
    lines = ["SOURCES"]
    lines += [_document_line(s) for s in context.documents]
    lines += [
        f"[{v.id}] Verified answer to {_quote(v.question)} — {_quote(v.answer)}"
        for v in context.verified
    ]
    lines += [_live_line(s, s.updated_at.astimezone(tz).date().isoformat()) for s in context.live]
    if len(lines) == 1:
        lines.append("(none)")
    lines += ["QUESTION", question]
    return "\n".join(lines)


class LLMAnswer(BaseModel):
    """The JSON object the prompt asks for (answer-pipeline.md step 4)."""

    model_config = ConfigDict(extra="ignore")

    answer: str
    confidence: int = Field(ge=0, le=100)
    cited_sources: list[str] = Field(default_factory=list)
    used_live_facts: list[str] = Field(default_factory=list)
    needs_clarification: bool = False
    clarifying_question: str | None = None
    reason: str = ""

    @field_validator("confidence", mode="before")
    @classmethod
    def _whole_number(cls, value: Any) -> Any:
        # Accept 100, 100.0 and "100"; reject booleans and fractions.
        if isinstance(value, bool):
            raise ValueError("confidence must be an integer 0-100")
        if isinstance(value, float) and not value.is_integer():
            raise ValueError("confidence must be an integer 0-100")
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
        return value

    @model_validator(mode="after")
    def _clarifying_question_present(self) -> "LLMAnswer":
        if self.needs_clarification and not (self.clarifying_question or "").strip():
            raise ValueError("needs_clarification is true but clarifying_question is empty")
        return self


def _json_text(content: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL)
    if fenced:
        return fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    return text[start : end + 1] if 0 <= start < end else text


def parse_answer(content: str) -> LLMAnswer:
    """Parse and validate the LLM's reply. Raises ValueError with a short reason."""
    try:
        data = json.loads(_json_text(content))
    except json.JSONDecodeError as exc:
        raise ValueError(f"not JSON: {exc.msg}") from None
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    try:
        return LLMAnswer.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'reply'}: {e['msg']}" for e in exc.errors()
        )
        raise ValueError(problems) from None


# Models on Groq (qwen, gpt-oss) often try to deliver the final JSON as a tool call ("answer",
# "json"); Groq rejects a call to a tool it wasn't offered. So the output schema is also
# offered as a tool, and the reply is accepted either as JSON text or as a call to it.
ANSWER_TOOL = "answer"
ANSWER_TOOL_DEFINITION = Tool(
    ANSWER_TOOL,
    "Give your final reply: the JSON object described in OUTPUT, as the arguments.",
    {
        "type": "object",
        "properties": {
            "answer": {"type": "string"},
            "confidence": {"type": "integer", "description": "0-100"},
            "cited_sources": {"type": "array", "items": {"type": "string"}},
            "used_live_facts": {"type": "array", "items": {"type": "string"}},
            "needs_clarification": {"type": "boolean"},
            "clarifying_question": {"type": ["string", "null"]},
            "reason": {"type": "string"},
        },
        "required": ["answer", "confidence"],
    },
)


def final_reply(response: LLMResponse) -> str:
    """The reply text to parse: the answer tool's arguments, or the content."""
    for call in response.tool_calls:
        if call.name == ANSWER_TOOL:
            return json.dumps(call.arguments, ensure_ascii=False)
    return response.content


@dataclass(frozen=True)
class Generation:
    output: LLMAnswer | None  # None: invalid after the retry
    raw: str  # the last reply (JSON text), kept as the draft when output is None
    model: str  # provider:model that produced the last reply
    tool_rounds: int
    live_sources: list[LiveSource]  # rows returned by tool calls (L#)
    source_ids: frozenset[str]  # every ID valid in this request (for SC-1)
    problem: str | None = None  # why the output was invalid
    retried: bool = False
    # For question_log.live_facts_used: the LLM's used_live_facts that match a fact seen in this
    # request, then every fact of each cited L# source (models garble these IDs).
    live_facts_used: list[str] = field(default_factory=list)


async def generate(
    question: str,
    context: Context,
    *,
    llm: LLM,
    tools: LiveTools,  # created with first_id after context.live
    system: str,
    business: BusinessConfig,
    max_tool_rounds: int,
) -> Generation:
    messages = [
        Message("system", system),
        Message("user", sources_message(question, context, business)),
    ]
    live_tools = await tools.definitions() if max_tool_rounds > 0 else []
    rounds = 0
    while True:
        can_look_up = rounds < max_tool_rounds
        offered = [*live_tools, ANSWER_TOOL_DEFINITION] if can_look_up else [ANSWER_TOOL_DEFINITION]
        response = await llm.chat(messages, offered, json=True)
        live_calls = [c for c in response.tool_calls if c.name != ANSWER_TOOL]
        answered = len(live_calls) < len(response.tool_calls)
        # Live calls made when they weren't offered aren't run; the reply then fails parsing.
        if answered or not (live_calls and can_look_up):
            break
        rounds += 1
        messages.append(Message("assistant", response.content, response.tool_calls))
        for call in live_calls:
            result = await tools.call(call)
            messages.append(Message("tool", result, tool_call_id=call.id, name=call.name))

    raw = final_reply(response)
    retried = False
    try:
        output: LLMAnswer | None = parse_answer(raw)
        problem = None
    except ValueError as exc:
        retried = True
        messages.append(Message("assistant", raw))
        messages.append(Message("user", RETRY_MESSAGE.format(problem=exc)))
        response = await llm.chat(messages, [ANSWER_TOOL_DEFINITION], json=True)
        raw = final_reply(response)
        try:
            output, problem = parse_answer(raw), None
        except ValueError as again:
            output, problem = None, str(again)

    live = [*context.live, *tools.sources]
    return Generation(
        output=output,
        raw=raw,
        model=response.model,
        tool_rounds=rounds,
        live_sources=list(tools.sources),
        source_ids=frozenset([*context.ids(), *(s.id for s in tools.sources)]),
        problem=problem,
        retried=retried,
        live_facts_used=[] if output is None else checked_live_facts(output, live),
    )


def checked_live_facts(output: LLMAnswer, live: Sequence[LiveSource]) -> list[str]:
    seen = set(fact_ids(live))
    cited = [s for s in live if s.id in output.cited_sources]
    valid = [f for f in output.used_live_facts if f in seen]
    return list(dict.fromkeys([*valid, *fact_ids(cited)]))
