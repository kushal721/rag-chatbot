"""Steps 0-6 of the answer pipeline (app/pipeline/answer.py)."""

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.business import load_business_config
from app.config import Settings
from app.embeddings import EmbeddingError, EmbeddingTask
from app.livedata.tools import LiveSource
from app.llm import LLMUnavailableError
from app.pipeline.answer import (
    CLARIFICATION_NOT_GROUNDED,
    INVALID_LLM_OUTPUT,
    LOW_CONFIDENCE,
    NO_RELEVANT_CONTEXT,
    VERIFIED_LABEL,
    PipelineDeps,
    PipelineResult,
    PublicSource,
    answer_question,
    answer_sources,
    normalise_question,
    snippet,
)
from app.pipeline.generate import Context, VerifiedContext, load_prompt
from app.pipeline.retrieval import DocumentSource
from app.repo.documents import NewChunk, NewDocument
from app.repo.live_data import DatasetDef, FieldDef
from app.repo.retrieval import ChunkHit
from app.repo.verified import RECHECK_MISSING_LIVE_FIELD, NewVerifiedAnswer
from tests.fakes import (
    FakeEmbedder,
    FakeLLM,
    FakeLogRow,
    FakeQuestionGroup,
    FakeRepo,
    FixedClock,
)

ROOT = Path(__file__).resolve().parents[2]
BUSINESS = load_business_config(ROOT / "app" / "business.json")
PROMPT = load_prompt()
TZ = ZoneInfo("Asia/Kathmandu")
SESSION = str(uuid.UUID(int=1))

ALTITUDE_CHUNK = "Annapurna Base Camp sits at 4,130 m above sea level."
PRICE_CHUNK = "The ABC trek price is USD 950 including permits."
PRICES = DatasetDef(
    name="trek_prices",
    title="Trek prices",
    key_field="key",
    fields=(FieldDef("trek_name", "text"), FieldDef("price_usd", "money", unit="USD")),
)


def answer_json(**overrides: Any) -> str:
    data: dict[str, Any] = {
        "answer": "Annapurna Base Camp is at 4,130 m.",
        "confidence": 100,
        "cited_sources": ["D1"],
        "used_live_facts": [],
        "needs_clarification": False,
        "clarifying_question": None,
        "reason": "Stated in D1.",
    }
    return json.dumps({**data, **overrides})


@dataclass
class World:
    repos: FakeRepo = field(default_factory=FakeRepo)
    embedder: FakeEmbedder = field(default_factory=FakeEmbedder)
    clock: FixedClock = field(default_factory=FixedClock)
    settings: Settings = field(
        # The bag-of-words FakeEmbedder scores lower than Gemini, so the cut-off is lower.
        default_factory=lambda: Settings(_env_file=None, retrieval_min_similarity=0.3)
    )

    async def add_document(self, *texts: str, title: str = "Annapurna Base Camp Trek") -> None:
        chunks = [
            NewChunk(i, text, None, 1, 1, self.embedder.vector(text))
            for i, text in enumerate(texts)
        ]
        document = NewDocument(
            "abc-trek", title, "abc.md", "text/markdown", date(2027, 1, 1), None, None
        )
        await self.repos.documents.store_version(document, chunks)

    async def add_prices(self, price: int = 950) -> None:
        await self.repos.live_data.create_dataset(PRICES)
        await self.repos.live_data.upsert_fact(
            "trek_prices", "abc", {"trek_name": "Annapurna Base Camp", "price_usd": price}, "seed"
        )

    async def add_verified(self, question: str, template: str) -> uuid.UUID:
        answer = await self.repos.verified.create(
            NewVerifiedAnswer(question, template, self.embedder.vector(question))
        )
        return answer.id

    async def ask(self, question: str, llm: FakeLLM | None = None, **kw: Any) -> PipelineResult:
        deps = PipelineDeps(
            repos=self.repos,
            embedder=kw.pop("embedder", self.embedder),
            llm=llm or FakeLLM(),
            clock=self.clock,
            settings=self.settings,
            business=BUSINESS,
            prompt=PROMPT,
        )
        return await answer_question(
            question, session_id=SESSION, client_hash=kw.pop("client_hash", "c1"), deps=deps
        )


@pytest.fixture
def world() -> World:
    return World()


# --- Answered -------------------------------------------------------------------------------


async def test_answered_with_document_source(world: World) -> None:
    await world.add_document(ALTITUDE_CHUNK)
    llm = FakeLLM(answer_json())

    result = await world.ask("How high is Annapurna Base Camp?", llm)

    assert result.outcome == "answered"
    assert result.reply.type == "answer"
    assert result.reply.message == "Annapurna Base Camp is at 4,130 m."
    assert result.sources == (
        PublicSource("document", "Annapurna Base Camp Trek", page=1, snippet=ALTITUDE_CHUNK),
    )
    assert (result.llm_confidence, result.final_confidence) == (100, 100)
    assert all(c.passed for c in result.checks)
    assert result.answer_shown == result.draft_answer == result.reply.message
    assert result.reason == "Stated in D1."
    assert result.model == "fake:fake"
    assert result.fallback_reason is None
    assert [s["id"] for s in result.log_sources] == ["D1"]
    assert result.embedding == world.embedder.vector("How high is Annapurna Base Camp?")
    assert len(llm.calls) == 1


async def test_question_is_masked_and_normalised_before_use(world: World) -> None:
    await world.add_document(ALTITUDE_CHUNK)
    llm = FakeLLM(answer_json())

    result = await world.ask("  How high is  Annapurna Base Camp? mail me at a@b.example ", llm)

    masked = "How high is Annapurna Base Camp? mail me at [email]"
    assert result.question_masked == masked
    assert world.embedder.calls == [([masked], "query")]
    assert "a@b.example" not in json.dumps([m.content for m in llm.calls[0][0]])


def test_normalise_question_keeps_casing() -> None:
    assert normalise_question("  How much\nis ABC?\t") == "How much is ABC?"


# --- Fallbacks ------------------------------------------------------------------------------


async def test_no_relevant_context_skips_the_llm(world: World) -> None:
    await world.add_document(ALTITUDE_CHUNK)
    llm = FakeLLM()  # any call would fail: no scripted reply

    result = await world.ask("Can I bring my dog?", llm)

    assert result.outcome == "fallback"
    assert result.fallback_reason == NO_RELEVANT_CONTEXT
    assert result.reply.type == "fallback"
    assert llm.calls == []
    assert result.llm_confidence is None and result.final_confidence is None
    assert result.sources == ()


async def test_no_documents_at_all_is_no_relevant_context(world: World) -> None:
    result = await world.ask("How high is Annapurna Base Camp?")
    assert result.fallback_reason == NO_RELEVANT_CONTEXT


async def test_llm_100_but_sc3_fails_gives_fallback_and_keeps_draft(world: World) -> None:
    await world.add_document(PRICE_CHUNK)
    draft = "The ABC trek costs USD 950."
    llm = FakeLLM(answer_json(answer=draft))

    result = await world.ask("What is the price of the ABC trek?", llm)

    assert result.outcome == "fallback"
    assert result.fallback_reason == LOW_CONFIDENCE
    assert result.reply.type == "fallback"
    assert "950" not in result.reply.message
    assert result.sources == ()
    assert result.llm_confidence == 100
    assert result.final_confidence == 70
    assert result.draft_answer == draft
    assert result.answer_shown is None
    sc3 = next(c for c in result.checks if c.name == "SC-3")
    assert not sc3.passed


async def test_fallback_offers_related_questions(world: World) -> None:
    await world.add_document(ALTITUDE_CHUNK)
    world.repos.question_groups.add(
        FakeQuestionGroup("What permits do I need?", review_status="approved")
    )
    llm = FakeLLM(answer_json(confidence=80))

    result = await world.ask("How high is Annapurna Base Camp?", llm)

    assert result.fallback_reason == LOW_CONFIDENCE
    assert result.reply.related_questions == ("What permits do I need?",)
    assert result.draft_answer == "Annapurna Base Camp is at 4,130 m."


async def test_invalid_json_twice_is_fallback(world: World) -> None:
    await world.add_document(ALTITUDE_CHUNK)
    llm = FakeLLM("not json", "still not json")

    result = await world.ask("How high is Annapurna Base Camp?", llm)

    assert result.outcome == "fallback"
    assert result.fallback_reason == INVALID_LLM_OUTPUT
    assert result.draft_answer == "still not json"
    assert result.llm_confidence is None
    assert len(llm.calls) == 2


async def test_empty_answer_at_100_is_not_shown(world: World) -> None:
    await world.add_document(ALTITUDE_CHUNK)
    result = await world.ask("How high is Annapurna Base Camp?", FakeLLM(answer_json(answer=" ")))
    assert result.outcome == "fallback"


# --- Clarification --------------------------------------------------------------------------


async def test_grounded_clarifying_question(world: World) -> None:
    await world.add_document(ALTITUDE_CHUNK)
    llm = FakeLLM(
        answer_json(
            answer="",
            confidence=40,
            cited_sources=[],
            needs_clarification=True,
            clarifying_question="Which trek do you mean?",
        )
    )

    result = await world.ask("How high is the Annapurna Base Camp trek?", llm)

    assert result.outcome == "clarified", result.fallback_reason
    assert result.reply.type == "clarification"
    assert result.reply.message == "Which trek do you mean?"
    assert result.answer_shown == "Which trek do you mean?"
    assert result.draft_answer == "Which trek do you mean?"


async def test_clarifying_question_with_ungrounded_fact_is_fallback(world: World) -> None:
    await world.add_document(ALTITUDE_CHUNK)
    llm = FakeLLM(
        answer_json(
            answer="",
            confidence=40,
            cited_sources=[],
            needs_clarification=True,
            clarifying_question="Do you mean the 12-day trek?",
        )
    )

    result = await world.ask("How high is Annapurna Base Camp?", llm)

    assert result.outcome == "fallback"
    assert result.fallback_reason == CLARIFICATION_NOT_GROUNDED


# --- Verified answers -----------------------------------------------------------------------


async def test_verified_direct_match_fills_live_value_without_llm(world: World) -> None:
    await world.add_prices(1450)
    question = "How much is the ABC trek?"
    answer_id = await world.add_verified(
        question, "The ABC trek costs {trek_prices.price_usd:abc|usd} per person."
    )
    llm = FakeLLM()

    result = await world.ask(question, llm)

    assert result.outcome == "verified"
    assert result.reply.type == "verified"
    assert result.reply.message == "The ABC trek costs USD 1,450 per person (as of 9 January 2027)."
    assert result.sources == (
        PublicSource("verified", VERIFIED_LABEL),
        PublicSource("live", "Trek prices", as_of=date(2027, 1, 9)),
    )
    assert result.final_confidence == 100
    assert result.llm_confidence is None
    assert result.live_facts_used == ("trek_prices:abc:price_usd",)
    assert result.log_sources[0]["verified_answer_id"] == str(answer_id)
    assert llm.calls == []


async def test_verified_with_missing_live_field_is_flagged_and_not_used(world: World) -> None:
    await world.add_prices()
    question = "How much is the ABC trek?"
    answer_id = await world.add_verified(question, "It costs {trek_prices.price_usd:ebc|usd}.")

    result = await world.ask(question)

    assert result.outcome == "fallback"  # nothing else relevant either
    flagged = world.repos.verified.answers[answer_id]
    assert flagged.needs_recheck
    assert flagged.recheck_reason == RECHECK_MISSING_LIVE_FIELD


async def test_verified_context_source_counts_as_relevant(world: World) -> None:
    # No documents; a verified answer of another wording is still context (V1 + its L1).
    await world.add_prices()
    await world.add_verified(
        "How much does the ABC trek cost per person?",
        "The ABC trek costs {trek_prices.price_usd:abc|usd}.",
    )
    world.settings = Settings(
        _env_file=None, verified_direct_threshold=0.99, verified_context_threshold=0.3
    )
    llm = FakeLLM(
        answer_json(
            answer="The ABC trek costs USD 950.",
            cited_sources=["V1", "L1"],
            used_live_facts=["trek_prices:abc:price_usd"],
        )
    )

    result = await world.ask("What is the ABC trek price?", llm)

    assert result.outcome == "answered", result.checks
    assert result.sources == (
        PublicSource("verified", VERIFIED_LABEL),
        PublicSource("live", "Trek prices", as_of=date(2027, 1, 9)),
    )
    assert result.live_facts_used == ("trek_prices:abc:price_usd",)
    assert [s["id"] for s in result.log_sources] == ["V1", "L1"]


# --- Limits and errors ----------------------------------------------------------------------


async def test_bot_switched_off_gives_fallback_without_providers(world: World) -> None:
    await world.repos.settings.set("bot_enabled", False)
    llm = FakeLLM(answer_json())
    result = await world.ask("How high is Annapurna Base Camp?", llm=llm)
    assert (result.outcome, result.reply.type) == ("fallback", "fallback")
    assert result.fallback_reason == "bot_disabled"
    assert "WhatsApp" in result.reply.message  # the contact line
    assert result.reply.related_questions == ()
    assert result.embedding is None  # so it joins no group
    assert (world.embedder.calls, llm.calls) == ([], [])

    await world.repos.settings.set("bot_enabled", True)
    assert (await world.ask("How high is Annapurna Base Camp?")).fallback_reason != "bot_disabled"


async def test_session_limit_gives_limit_reply_without_embedding(world: World) -> None:
    limit = world.settings.max_questions_per_session_per_day
    for _ in range(limit):
        world.repos.question_log.add(FakeLogRow(world.clock.now(), session_id=SESSION))

    result = await world.ask("How high is Annapurna Base Camp?")

    assert result.outcome == "rate_limited"
    assert result.reply.type == "limit"
    assert result.fallback_reason == "session_limit"
    assert world.embedder.calls == []


async def test_client_limit_across_sessions(world: World) -> None:
    limit = world.settings.max_questions_per_ip_per_day
    for i in range(limit):
        world.repos.question_log.add(
            FakeLogRow(world.clock.now(), session_id=f"s{i}", client_hash="c1")
        )
    result = await world.ask("How high is Annapurna Base Camp?")
    assert result.fallback_reason == "client_limit"


async def test_llm_error_gives_error_reply(world: World) -> None:
    await world.add_document(ALTITUDE_CHUNK)
    llm = FakeLLM(LLMUnavailableError("groq", "down"))

    result = await world.ask("How high is Annapurna Base Camp?", llm)

    assert result.outcome == "error"
    assert result.reply.type == "error"
    assert result.fallback_reason == "error:generate"
    assert result.embedding is not None  # still logged and grouped


class BrokenEmbedder:
    async def embed(self, texts: Sequence[str], task: EmbeddingTask) -> list[list[float]]:
        raise EmbeddingError("quota")


async def test_embedding_error_gives_error_reply(world: World) -> None:
    result = await world.ask("How high is Annapurna Base Camp?", embedder=BrokenEmbedder())
    assert result.outcome == "error"
    assert result.fallback_reason == "error:embed"
    assert result.embedding is None


async def test_result_records_time_and_session(world: World) -> None:
    result = await world.ask("Can I bring my dog?", client_hash=None)
    assert result.created_at == world.clock.now()
    assert result.session_id == SESSION
    assert result.client_hash is None
    assert result.latency_ms >= 0
    assert isinstance(result.public_id, uuid.UUID)


# --- Public sources -------------------------------------------------------------------------


def doc(i: int, text: str, page: int | None = 2) -> DocumentSource:
    hit = ChunkHit(i, uuid.uuid4(), "abc", "ABC Trek", i, None, text, page, page, 0.8)
    return DocumentSource(f"D{i}", hit, 0.01)


def live(i: int, day: int, filled_in: str | None = None, key: str = "abc") -> LiveSource:
    return LiveSource(
        f"L{i}",
        "trek_prices",
        "trek_prices" if filled_in else "Trek prices",
        key,
        {"price_usd": 950},
        datetime(2027, 1, day, 6, tzinfo=UTC),
        filled_in,
    )


def test_answer_sources_in_citation_order_deduplicated() -> None:
    context = Context(
        documents=[doc(1, "One."), doc(2, "Two."), doc(3, "One again.", page=2)],
        verified=[VerifiedContext("V1", "q", "a")],
        live=[live(1, 5, filled_in="V1")],
    )
    tool_rows = [live(2, 7, key="ebc")]

    sources = answer_sources(
        ["D2", "V1", "D2", "L2", "X9"], context, tool_rows, {"trek_prices": "Trek prices"}, TZ
    )

    assert sources == (
        PublicSource("document", "ABC Trek", page=2, snippet="Two."),
        PublicSource("verified", VERIFIED_LABEL),
        # one entry per data set, dated by its oldest row
        PublicSource("live", "Trek prices", as_of=date(2027, 1, 5)),
    )


def test_snippet_cuts_on_a_word() -> None:
    text = "word " * 100
    cut = snippet(text, limit=22)
    assert cut == "word word word word…"
    assert snippet("  short\n text ") == "short text"
