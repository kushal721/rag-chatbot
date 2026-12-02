"""Step 4: prompt, sources block, tool loop and JSON validation (app/pipeline/generate.py)."""

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.business import BusinessConfig, load_business_config
from app.ingest.chunk import PATH_SEPARATOR
from app.livedata.tools import GET_LIVE_FACTS, LiveSource, LiveTools
from app.llm import LLMResponse, LLMUnavailableError, ToolCall
from app.pipeline.generate import (
    ANSWER_TOOL,
    PROMPT_PATH,
    Context,
    Generation,
    PromptError,
    VerifiedContext,
    extract_prompt,
    generate,
    load_prompt,
    parse_answer,
    sources_message,
    system_prompt,
)
from app.pipeline.retrieval import DocumentSource
from app.repo.live_data import DatasetDef, FieldDef
from app.repo.retrieval import ChunkHit
from tests.fakes import KATHMANDU, FakeLiveDataRepo, FakeLLM

ROOT = Path(__file__).resolve().parents[2]
TZ = ZoneInfo("Asia/Kathmandu")
NOW = datetime(2027, 1, 9, 10, 0, tzinfo=KATHMANDU)


@pytest.fixture(scope="module")
def business() -> BusinessConfig:
    return load_business_config(ROOT / "app" / "business.json")


def answer_json(**overrides: Any) -> str:
    data: dict[str, Any] = {
        "answer": "ABC is at 4,130 m.",
        "confidence": 100,
        "cited_sources": ["D1"],
        "used_live_facts": [],
        "needs_clarification": False,
        "clarifying_question": None,
        "reason": "Stated in D1.",
    }
    return json.dumps({**data, **overrides})


def doc(
    i: int, text: str, *, page: int | None = None, page_to: int | None = None, heading: str = ""
) -> DocumentSource:
    hit = ChunkHit(
        chunk_id=i,
        document_id=uuid.uuid4(),
        slug="abc-trek",
        title="Annapurna Base Camp Trek",
        chunk_index=i,
        heading_path=heading or None,
        text=text,
        page_from=page,
        page_to=page_to if page_to is not None else page,
        similarity=0.8,
    )
    return DocumentSource(id=f"D{i}", hit=hit, score=0.01)


PRICES = DatasetDef(
    name="trek_prices",
    title="Trek prices",
    key_field="key",
    fields=(FieldDef("trek_name", "text"), FieldDef("price_usd", "money", unit="USD")),
)


@pytest.fixture
async def tools() -> LiveTools:
    repo = FakeLiveDataRepo()
    await repo.create_dataset(PRICES)
    await repo.upsert_fact("trek_prices", "abc", {"trek_name": "ABC", "price_usd": 950}, "seed")
    return LiveTools(repo, TZ)


async def run(
    llm: FakeLLM,
    tools: LiveTools,
    business: BusinessConfig,
    *,
    context: Context | None = None,
    max_tool_rounds: int = 3,
) -> Generation:
    return await generate(
        "How high is ABC?",
        context or Context(documents=[doc(1, "ABC (4,130 m)")]),
        llm=llm,
        tools=tools,
        system="SYSTEM",
        business=business,
        max_tool_rounds=max_tool_rounds,
    )


# --- prompt -----------------------------------------------------------------------------------


def test_prompt_loaded_from_docs(business: BusinessConfig) -> None:
    template = load_prompt(PROMPT_PATH)
    assert template.startswith("You answer customer questions for {business_name}")
    assert "```" not in template
    assert "PROMPT" not in template
    filled = system_prompt(template, business, NOW)
    assert "You answer customer questions for Yeti Ridge Treks, a (fictional)" in filled
    assert "Today is Saturday, 9 January 2027 (Asia/Kathmandu)." in filled
    # JSON braces in the OUTPUT example are untouched.
    assert '{"answer": string, "confidence": integer' in filled
    assert "{business_name}" not in filled


def test_extract_prompt_errors() -> None:
    with pytest.raises(PromptError, match="markers"):
        extract_prompt("no markers here")
    with pytest.raises(PromptError, match="today_local, timezone"):
        extract_prompt(
            "<!-- PROMPT START -->\n```\n{business_name} {business_description}\n```\n"
            "<!-- PROMPT END -->"
        )


# --- sources block ----------------------------------------------------------------------------


def test_sources_message_format(business: BusinessConfig) -> None:
    live = LiveSource(
        id="L1",
        dataset="trek_prices",
        title="Trek prices",
        key="abc",
        values={"price_usd": 950},
        updated_at=datetime(2027, 1, 4, 20, 0, tzinfo=ZoneInfo("UTC")),  # 5 Jan in Kathmandu
        filled_in="V2",
    )
    context = Context(
        documents=[
            doc(3, "Day 6: Trek from Deurali (3,200 m)\n to ABC (4,130 m).", page=2),
            doc(4, "Pack layers.", page=3, page_to=4),
            doc(5, "Insurance is required.", heading=f"FAQ{PATH_SEPARATOR}Insurance"),
        ],
        verified=[
            VerifiedContext("V1", "Do I need travel insurance?", "Yes."),
            VerifiedContext("V2", "How much is the ABC trek?", "USD 950 (as of 5 January 2027)."),
        ],
        live=[live],
    )
    assert sources_message("How high is ABC?", context, business).splitlines() == [
        "SOURCES",
        '[D3] Document: "Annapurna Base Camp Trek" p.2 — '
        '"Day 6: Trek from Deurali (3,200 m) to ABC (4,130 m)."',
        '[D4] Document: "Annapurna Base Camp Trek" pp.3-4 — "Pack layers."',
        f'[D5] Document: "Annapurna Base Camp Trek", section "FAQ{PATH_SEPARATOR}Insurance" — '
        '"Insurance is required."',
        '[V1] Verified answer to "Do I need travel insurance?" — "Yes."',
        '[V2] Verified answer to "How much is the ABC trek?" — "USD 950 (as of 5 January 2027)."',
        "[L1] Live data (filled placeholder in V2) — trek_prices / abc / price_usd = 950, "
        "updated 2027-01-05",
        "QUESTION",
        "How high is ABC?",
    ]
    assert context.ids() == ["D3", "D4", "D5", "V1", "V2", "L1"]


def test_sources_message_empty(business: BusinessConfig) -> None:
    assert sources_message("Hi?", Context(), business) == "SOURCES\n(none)\nQUESTION\nHi?"


# --- JSON validation --------------------------------------------------------------------------


def test_parse_answer_full() -> None:
    out = parse_answer(answer_json(used_live_facts=["trek_prices:abc:price_usd"]))
    assert (out.answer, out.confidence, out.cited_sources) == ("ABC is at 4,130 m.", 100, ["D1"])
    assert out.used_live_facts == ["trek_prices:abc:price_usd"]


@pytest.mark.parametrize(
    "content",
    [
        "```json\n" + answer_json() + "\n```",
        "```\n" + answer_json() + "\n```",
        "Here you go:\n" + answer_json(),
        "<think>check D1</think>\n" + answer_json(),
        answer_json(confidence=100.0),
        answer_json(confidence="100"),
        answer_json(extra_field="ignored"),
    ],
)
def test_parse_answer_tolerates_wrapping(content: str) -> None:
    assert parse_answer(content).confidence == 100


def test_optional_fields_default() -> None:
    out = parse_answer('{"answer": "x", "confidence": 0}')
    assert (out.cited_sources, out.used_live_facts, out.needs_clarification) == ([], [], False)
    assert (out.clarifying_question, out.reason) == (None, "")


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ("", "not JSON"),
        ("The price is 950", "not JSON"),
        ("[1, 2]", "not a JSON object"),
        ('{"confidence": 100}', "answer: Field required"),
        (answer_json(confidence=101), "confidence"),
        (answer_json(confidence=-1), "confidence"),
        (answer_json(confidence=99.5), "confidence"),
        (answer_json(confidence=True), "confidence"),
        (answer_json(confidence="high"), "confidence"),
        (answer_json(answer=None), "answer"),
        (answer_json(cited_sources="D1"), "cited_sources"),
        (answer_json(needs_clarification=True), "clarifying_question is empty"),
    ],
)
def test_parse_answer_rejects(content: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        parse_answer(content)


def test_clarification_valid() -> None:
    out = parse_answer(
        answer_json(answer="", needs_clarification=True, clarifying_question="Which trek?")
    )
    assert out.needs_clarification and out.clarifying_question == "Which trek?"


# --- generate ---------------------------------------------------------------------------------


async def test_answer_without_tools(tools: LiveTools, business: BusinessConfig) -> None:
    llm = FakeLLM(answer_json(), model="groq:m")
    result = await run(llm, tools, business)
    assert result.output is not None and result.output.confidence == 100
    assert (result.model, result.tool_rounds, result.retried, result.problem) == (
        "groq:m",
        0,
        False,
        None,
    )
    assert result.live_sources == []
    assert result.source_ids == frozenset({"D1"})

    [(messages, offered, json_mode)] = llm.calls
    assert [m.role for m in messages] == ["system", "user"]
    assert messages[0].content == "SYSTEM"
    assert messages[1].content.endswith("QUESTION\nHow high is ABC?")
    assert [t.name for t in offered] == ["list_live_datasets", GET_LIVE_FACTS, ANSWER_TOOL]
    assert json_mode is True


async def test_tool_loop_adds_live_sources(tools: LiveTools, business: BusinessConfig) -> None:
    call = ToolCall("c1", GET_LIVE_FACTS, {"dataset": "trek_prices", "key": "abc"})
    llm = FakeLLM(
        LLMResponse("", (call,), model="groq:m"),
        answer_json(answer="USD 950", cited_sources=["L1"]),
    )
    result = await run(llm, tools, business)
    assert result.tool_rounds == 1
    assert [s.id for s in result.live_sources] == ["L1"]
    assert result.source_ids == frozenset({"D1", "L1"})

    messages = llm.calls[1][0]
    assert [m.role for m in messages] == ["system", "user", "assistant", "tool"]
    assert messages[2].tool_calls == (call,)
    tool_message = messages[3]
    assert (tool_message.tool_call_id, tool_message.name) == ("c1", GET_LIVE_FACTS)
    assert json.loads(tool_message.content)["rows"][0]["source"] == "L1"


async def test_parallel_tool_calls_in_one_round(tools: LiveTools, business: BusinessConfig) -> None:
    calls = (
        ToolCall("c1", GET_LIVE_FACTS, {"dataset": "trek_prices", "key": "abc"}),
        ToolCall("c2", "list_live_datasets", {}),
    )
    llm = FakeLLM(LLMResponse("", calls), answer_json())
    result = await run(llm, tools, business)
    assert result.tool_rounds == 1
    assert [m.tool_call_id for m in llm.calls[1][0] if m.role == "tool"] == ["c1", "c2"]


async def test_tools_not_offered_after_max_rounds(
    tools: LiveTools, business: BusinessConfig
) -> None:
    call = ToolCall("c1", GET_LIVE_FACTS, {"dataset": "trek_prices"})
    llm = FakeLLM(LLMResponse("", (call,)), LLMResponse("", (call,)), answer_json())
    result = await run(llm, tools, business, max_tool_rounds=2)
    assert result.tool_rounds == 2
    assert [[t.name for t in offered] for _, offered, _ in llm.calls][2] == [ANSWER_TOOL]
    assert [len(offered) for _, offered, _ in llm.calls] == [3, 3, 1]
    assert result.output is not None


async def test_zero_rounds_offers_no_tools(tools: LiveTools, business: BusinessConfig) -> None:
    llm = FakeLLM(answer_json())
    await run(llm, tools, business, max_tool_rounds=0)
    assert [t.name for t in llm.calls[0][1]] == [ANSWER_TOOL]


async def test_tool_call_after_limit_is_not_run(tools: LiveTools, business: BusinessConfig) -> None:
    # A model that calls a tool although none was offered gets the JSON retry, not the tool.
    call = ToolCall("c1", GET_LIVE_FACTS, {"dataset": "trek_prices"})
    llm = FakeLLM(LLMResponse("", (call,)), answer_json())
    result = await run(llm, tools, business, max_tool_rounds=0)
    assert result.retried and result.output is not None
    assert result.live_sources == []


async def test_invalid_json_retried_once(tools: LiveTools, business: BusinessConfig) -> None:
    llm = FakeLLM("The answer is 4,130 m.", answer_json(), model="groq:m")
    result = await run(llm, tools, business)
    assert result.output is not None and result.retried
    retry_messages, offered, json_mode = llm.calls[1]
    assert ([t.name for t in offered], json_mode) == ([ANSWER_TOOL], True)
    assert retry_messages[-2].role == "assistant"
    assert retry_messages[-2].content == "The answer is 4,130 m."
    assert retry_messages[-1].role == "user"
    assert "not a valid JSON object" in retry_messages[-1].content
    assert "not JSON" in retry_messages[-1].content


async def test_still_invalid_after_retry(tools: LiveTools, business: BusinessConfig) -> None:
    llm = FakeLLM("4,130 m", answer_json(confidence=150), model="gemini:g")
    result = await run(llm, tools, business)
    assert result.output is None
    assert result.retried
    assert result.raw == answer_json(confidence=150)  # kept as the draft
    assert result.model == "gemini:g"
    assert result.problem is not None and "confidence" in result.problem
    assert len(llm.calls) == 2


async def test_provider_error_propagates(tools: LiveTools, business: BusinessConfig) -> None:
    llm = FakeLLM(LLMUnavailableError("groq", "HTTP 503"))
    with pytest.raises(LLMUnavailableError):
        await run(llm, tools, business)


async def test_provider_error_on_retry_propagates(
    tools: LiveTools, business: BusinessConfig
) -> None:
    llm = FakeLLM("not json", LLMUnavailableError("groq", "HTTP 503"))
    with pytest.raises(LLMUnavailableError):
        await run(llm, tools, business)


async def test_placeholder_sources_count_as_ids(business: BusinessConfig) -> None:
    repo = FakeLiveDataRepo()
    await repo.create_dataset(PRICES)
    await repo.upsert_fact("trek_prices", "abc", {"trek_name": "ABC", "price_usd": 950}, "seed")
    placeholder = LiveSource("L1", "trek_prices", "Trek prices", "abc", {"price_usd": 950}, NOW)
    tools = LiveTools(repo, TZ, first_id=2)
    call = ToolCall("c1", GET_LIVE_FACTS, {"dataset": "trek_prices", "key": "abc"})
    llm = FakeLLM(LLMResponse("", (call,)), answer_json())
    context = Context(verified=[VerifiedContext("V1", "ABC price?", "USD 950")], live=[placeholder])
    result = await run(llm, tools, business, context=context)
    assert result.source_ids == frozenset({"V1", "L1", "L2"})
    assert [s.id for s in result.live_sources] == ["L2"]


# --- answer delivered as a tool call ----------------------------------------------------------


def answer_call(**overrides: Any) -> LLMResponse:
    return LLMResponse("", (ToolCall("a1", ANSWER_TOOL, json.loads(answer_json(**overrides))),))


async def test_answer_tool_call_accepted(tools: LiveTools, business: BusinessConfig) -> None:
    llm = FakeLLM(answer_call(confidence=95))
    result = await run(llm, tools, business)
    assert result.output is not None and result.output.confidence == 95
    assert json.loads(result.raw)["confidence"] == 95
    assert len(llm.calls) == 1


async def test_answer_tool_wins_over_live_calls(tools: LiveTools, business: BusinessConfig) -> None:
    live = ToolCall("c1", GET_LIVE_FACTS, {"dataset": "trek_prices"})
    final = ToolCall("a1", ANSWER_TOOL, json.loads(answer_json()))
    llm = FakeLLM(LLMResponse("", (live, final)))
    result = await run(llm, tools, business)
    assert result.output is not None
    assert (result.tool_rounds, result.live_sources) == (0, [])


async def test_invalid_answer_tool_call_retried(tools: LiveTools, business: BusinessConfig) -> None:
    llm = FakeLLM(answer_call(confidence="high"), answer_json())
    result = await run(llm, tools, business)
    assert result.output is not None and result.retried
    retry_messages = llm.calls[1][0]
    assert retry_messages[-2].role == "assistant"
    assert retry_messages[-2].tool_calls == ()
    assert json.loads(retry_messages[-2].content)["confidence"] == "high"
    assert "confidence" in retry_messages[-1].content


def test_answer_tool_schema_matches_output() -> None:
    from app.pipeline.generate import ANSWER_TOOL_DEFINITION, LLMAnswer

    schema = ANSWER_TOOL_DEFINITION.parameters
    assert set(schema["properties"]) == set(LLMAnswer.model_fields)
    assert schema["required"] == ["answer", "confidence"]
    # The prompt allows null (string|null); Groq validates tool arguments against the schema.
    assert schema["properties"]["clarifying_question"]["type"] == ["string", "null"]


async def test_live_facts_used_checked_against_request(business: BusinessConfig) -> None:
    repo = FakeLiveDataRepo()
    await repo.create_dataset(PRICES)
    await repo.upsert_fact("trek_prices", "abc", {"trek_name": "ABC", "price_usd": 950}, "seed")
    placeholder = LiveSource(
        "L1", "trek_prices", "Trek prices", "ebc", {"price_usd": 1450}, NOW, filled_in="V1"
    )
    context = Context(
        verified=[VerifiedContext("V1", "EBC price?", "USD 1450")], live=[placeholder]
    )
    tools = LiveTools(repo, TZ, first_id=2)
    call = ToolCall("c1", GET_LIVE_FACTS, {"dataset": "trek_prices", "key": "abc"})
    reply = answer_json(
        cited_sources=["L2"],
        used_live_facts=[
            "trek_prices:key:abc:price_usd",  # malformed: dropped
            "trek_prices:ebc:price_usd",  # seen in this request (placeholder L1): kept
            "trek_prices:manaslu:price_usd",  # never seen: dropped
        ],
    )
    llm = FakeLLM(LLMResponse("", (call,)), reply)
    result = await run(llm, tools, business, context=context)
    # Valid entries first, then every fact of each cited L# source.
    assert result.live_facts_used == [
        "trek_prices:ebc:price_usd",
        "trek_prices:abc:trek_name",
        "trek_prices:abc:price_usd",
    ]


async def test_live_facts_used_empty_without_output(
    tools: LiveTools, business: BusinessConfig
) -> None:
    result = await run(FakeLLM("x", "y"), tools, business)
    assert result.output is None
    assert result.live_facts_used == []
