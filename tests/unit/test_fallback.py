"""Fallback, clarification, limit and error replies; related questions (pipeline/fallback.py)."""

import json
import logging
import math
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from app.business import BusinessConfig, load_business_config
from app.config import Settings
from app.pipeline.fallback import (
    MAX_RELATED,
    Reply,
    clarification_reply,
    error_reply,
    fallback_reply,
    fill_contact,
    find_related,
    limit_reply,
    select_related,
)
from app.repo.verified import NewVerifiedAnswer, VerifiedAnswer, VerifiedMatch
from tests.fakes import FakeQuestionGroup, FakeQuestionGroupsRepo, FakeVerifiedAnswersRepo

ROOT = Path(__file__).resolve().parents[2]
BUSINESS = load_business_config(ROOT / "app" / "business.json")
TODAY = date(2027, 1, 9)
MIN = 0.60
HOURS = BUSINESS.contact.office_hours  # contains en dashes


def answer(question: str, **changes: Any) -> VerifiedAnswer:
    fields: dict[str, Any] = {
        "id": uuid.uuid4(),
        "question": question,
        "answer_template": "…",
        "version": 1,
        "status": "active",
        "supersedes_id": None,
        "group_id": None,
        "related_document_ids": (),
        "review_by": None,
        "needs_recheck": False,
        "recheck_reason": None,
        "approved_by": None,
        "approved_at": datetime(2027, 1, 1, tzinfo=UTC),
    }
    fields.update(changes)
    return VerifiedAnswer(**fields)


def match(question: str, similarity: float) -> VerifiedMatch:
    return VerifiedMatch(answer(question), similarity)


# --- Templates ---------------------------------------------------------------------------


def test_fill_contact() -> None:
    text = fill_contact("WhatsApp {whatsapp}, email {email}, {office_hours}.", BUSINESS)
    assert text == f"WhatsApp +977 9800000000, email hello@yetiridge.example, {HOURS}."


def test_fallback_without_related() -> None:
    reply = fallback_reply(BUSINESS)
    assert reply.type == "fallback"
    assert reply.related_questions == ()
    assert reply.message == (
        "Sorry, I couldn't find a reliable answer to that in our information. "
        "For anything else, our team is happy to help on WhatsApp (+977 9800000000) or by "
        f"email (hello@yetiridge.example), {HOURS}."
    )
    assert "{" not in reply.message
    assert "I can help with" not in reply.message


def test_fallback_with_related_ends_with_intro() -> None:
    related = ["How long is the ABC trek?", "What permits do I need?"]
    reply = fallback_reply(BUSINESS, related)
    assert reply.related_questions == tuple(related)
    assert reply.message.startswith("Sorry, I couldn't find a reliable answer")
    assert "hello@yetiridge.example" in reply.message
    assert reply.message.endswith("I can help with questions like:")


def test_fallback_keeps_at_most_three() -> None:
    reply = fallback_reply(BUSINESS, ["a?", "b?", "c?", "d?"])
    assert reply.related_questions == ("a?", "b?", "c?")
    assert MAX_RELATED == 3


def test_limit_and_error_replies() -> None:
    limit = limit_reply(BUSINESS)
    error = error_reply(BUSINESS)
    assert (limit.type, error.type) == ("limit", "error")
    assert limit.message.startswith("You've reached today's question limit.")
    assert "+977 9800000000" in limit.message and "hello@yetiridge.example" in limit.message
    assert error.message.startswith("Sorry, something went wrong on our side.")
    assert "+977 9800000000" in error.message
    assert limit.related_questions == error.related_questions == ()


def test_templates_come_from_business_config() -> None:
    raw = json.loads((ROOT / "app" / "business.json").read_text("utf-8"))
    raw["contact"]["whatsapp"] = "+977 9811111111"
    raw["fallback"]["message"] = "Hmm, not sure."
    raw["fallback"]["limit_message"] = "Enough for today. {email}"
    other = BusinessConfig.model_validate(raw)
    assert fallback_reply(other).message.startswith("Hmm, not sure. ")
    assert "+977 9811111111" in fallback_reply(other).message
    assert limit_reply(other).message == "Enough for today. hello@yetiridge.example"


def test_clarification_reply() -> None:
    reply = clarification_reply("  Which trek do you mean: ABC or EBC?\n")
    assert reply == Reply("clarification", "Which trek do you mean: ABC or EBC?")
    with pytest.raises(ValueError, match="empty"):
        clarification_reply("   ")


# --- select_related ----------------------------------------------------------------------


def test_nearest_verified_above_threshold_in_order() -> None:
    matches = [
        match("How long is the ABC trek?", 0.78),
        match("What permits do I need for ABC?", 0.70),
        match("Is vegetarian food available?", 0.61),
        match("Do you have wifi?", 0.62),
    ]
    assert select_related("ABC price?", matches, [], min_similarity=MIN) == (
        "How long is the ABC trek?",
        "What permits do I need for ABC?",
        "Is vegetarian food available?",
    )


def test_threshold_is_inclusive_and_low_matches_skipped() -> None:
    matches = [match("Exactly at threshold?", 0.60), match("Too far?", 0.5999)]
    assert select_related("q", matches, [], min_similarity=MIN) == ("Exactly at threshold?",)


def test_groups_used_only_when_no_verified_match() -> None:
    groups = ["Refund policy?", "ABC length?"]
    assert select_related("q", [match("Far?", 0.3)], groups, min_similarity=MIN) == (
        "Refund policy?",
        "ABC length?",
    )
    near = [match("Near?", 0.7)]
    assert select_related("q", near, groups, min_similarity=MIN) == ("Near?",)


def test_never_suggests_the_question_asked_or_duplicates() -> None:
    matches = [
        match("How much is the ABC trek?", 0.79),
        match("How long is the ABC trek?", 0.75),
        match("how long is the  ABC trek", 0.74),
    ]
    assert select_related("How much is the ABC trek", matches, [], min_similarity=MIN) == (
        "How long is the ABC trek?",
    )
    groups = ["How much is the ABC trek?", "Refund policy?", "refund policy"]
    assert select_related("How much is the ABC trek?", [], groups, min_similarity=MIN) == (
        "Refund policy?",
    )


def test_excluded_answers_skipped() -> None:
    broken = match("ABC departures?", 0.8)
    ok = match("ABC length?", 0.7)
    result = select_related("q", [broken, ok], [], min_similarity=MIN, exclude={broken.answer.id})
    assert result == ("ABC length?",)


def test_nothing_to_suggest() -> None:
    assert select_related("q", [], [], min_similarity=MIN) == ()
    assert select_related("Refund?", [], ["refund"], min_similarity=MIN) == ()


def test_limit() -> None:
    matches = [match(f"Question {i}?", 0.9 - i / 100) for i in range(6)]
    assert len(select_related("q", matches, [], min_similarity=MIN)) == 3
    assert select_related("q", matches, [], min_similarity=MIN, limit=1) == ("Question 0?",)


def test_setting_default() -> None:
    assert Settings(_env_file=None).related_min_similarity == 0.60  # type: ignore[call-arg]


# --- find_related ------------------------------------------------------------------------

DIM = 8


def vector(similarity_to_axis0: float) -> list[float]:
    values = [0.0] * DIM
    values[0] = similarity_to_axis0
    values[1] = math.sqrt(1 - similarity_to_axis0**2)
    return values


QUERY = vector(1.0)


async def add_verified(repo: FakeVerifiedAnswersRepo, question: str, sim: float) -> VerifiedAnswer:
    return await repo.create(NewVerifiedAnswer(question, "…", vector(sim)))


async def test_find_related_from_verified() -> None:
    verified, groups = FakeVerifiedAnswersRepo(), FakeQuestionGroupsRepo()
    await add_verified(verified, "How long is the ABC trek?", 0.75)
    excluded = await add_verified(verified, "ABC departures?", 0.9)
    await add_verified(verified, "Far away?", 0.2)
    groups.add(FakeQuestionGroup("Refund policy?", 5, "approved"))
    related = await find_related(
        "ABC price?",
        QUERY,
        verified=verified,
        groups=groups,
        today=TODAY,
        min_similarity=MIN,
        exclude={excluded.id},
    )
    assert related == ("How long is the ABC trek?",)


async def test_find_related_falls_back_to_groups() -> None:
    verified, groups = FakeVerifiedAnswersRepo(), FakeQuestionGroupsRepo()
    await add_verified(verified, "Far away?", 0.2)
    groups.add(FakeQuestionGroup("Refund policy?", 5, "approved"))
    groups.add(FakeQuestionGroup("Wifi?", 50, "needs_review"))
    groups.add(FakeQuestionGroup("ABC price?", 9, "approved"))  # the question asked
    related = await find_related(
        "abc price", QUERY, verified=verified, groups=groups, today=TODAY, min_similarity=MIN
    )
    assert related == ("Refund policy?",)


class BrokenRepo:
    async def search(self, *args: object, **kwargs: object) -> list[VerifiedMatch]:
        raise RuntimeError("database is down")

    async def top_approved_questions(self, *, limit: int) -> list[str]:
        raise RuntimeError("database is down")


async def test_find_related_failure_returns_nothing(caplog: pytest.LogCaptureFixture) -> None:
    broken = BrokenRepo()
    with caplog.at_level(logging.WARNING, logger="app.pipeline.fallback"):
        related = await find_related(
            "q",
            QUERY,
            verified=broken,  # type: ignore[arg-type]
            groups=broken,
            today=TODAY,
            min_similarity=MIN,
        )
    assert related == ()
    assert "related questions lookup failed" in caplog.text


async def test_find_related_group_failure_returns_nothing() -> None:
    related = await find_related(
        "q",
        QUERY,
        verified=FakeVerifiedAnswersRepo(),
        groups=BrokenRepo(),
        today=TODAY,
        min_similarity=MIN,
    )
    assert related == ()
