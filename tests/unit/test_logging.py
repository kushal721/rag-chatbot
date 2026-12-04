"""Step 7: question_log row and group upsert (app/pipeline/logging.py)."""

import dataclasses
import logging
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

import pytest

from app.business import load_business_config
from app.config import Settings
from app.pipeline.answer import PipelineResult
from app.pipeline.fallback import Reply
from app.pipeline.logging import (
    checks_json,
    choose_group,
    latest_answer,
    log_entry,
    log_result,
    needs_review,
    record_feedback,
    review_status,
)
from app.pipeline.safety import CheckResult
from app.repo.question_groups import GroupCandidate, ReviewStatus
from app.repo.verified import NewVerifiedAnswer
from tests.fakes import FakeEmbedder, FakeQuestionGroup, FakeRepo, FixedClock

ROOT = Path(__file__).resolve().parents[2]
BUSINESS = load_business_config(ROOT / "app" / "business.json")
ENTITIES = BUSINESS.entities
SETTINGS = Settings(_env_file=None)
EMBED = FakeEmbedder()
NOW = FixedClock().now()
SC3_FAILED = CheckResult("SC-3", False, 70, "amounts not from live data: 950")


def result(question: str = "How much is the ABC trek?", **changes: Any) -> PipelineResult:
    fields: dict[str, Any] = {
        "public_id": uuid.uuid4(),
        "reply": Reply("answer", "The ABC trek is 10 days."),
        "outcome": "answered",
        "question_masked": question,
        "session_id": "s1",
        "client_hash": "c1",
        "created_at": NOW,
        "latency_ms": 1200,
        "embedding": EMBED.vector(question),
        "llm_confidence": 100,
        "final_confidence": 100,
        "checks": (CheckResult("SC-1", True, None, "cites D1"),),
        "reason": "Stated in D1.",
        "draft_answer": "The ABC trek is 10 days.",
        "answer_shown": "The ABC trek is 10 days.",
        "log_sources": ({"id": "D1", "kind": "document", "chunk_id": 7},),
        "live_facts_used": (),
        "model": "groq:test",
    }
    fields.update(changes)
    return PipelineResult(**fields)


def below_100(question: str = "How much is the ABC trek?", **changes: Any) -> PipelineResult:
    base: dict[str, Any] = {
        "reply": Reply("fallback", "Sorry..."),
        "outcome": "fallback",
        "final_confidence": 70,
        "checks": (SC3_FAILED,),
        "answer_shown": None,
        "draft_answer": "The ABC trek costs USD 950.",
        "fallback_reason": "low_confidence",
    }
    return result(question, **{**base, **changes})


def candidate(question: str, similarity: float, **changes: Any) -> GroupCandidate:
    fields: dict[str, Any] = {
        "id": uuid.uuid4(),
        "canonical_question": question,
        "review_status": "needs_review",
        "has_active_verified": False,
        "similarity": similarity,
    }
    fields.update(changes)
    return GroupCandidate(**fields)


# --- Log row --------------------------------------------------------------------------------


def test_log_entry_keeps_draft_checks_and_reason() -> None:
    r = below_100()
    entry = log_entry(r)
    assert entry.public_id == r.public_id
    assert entry.question_masked == "How much is the ABC trek?"
    assert entry.outcome == "fallback"
    assert (entry.llm_confidence, entry.final_confidence) == (100, 70)
    assert entry.draft_answer == "The ABC trek costs USD 950."
    assert entry.answer_shown is None
    assert entry.checks == {
        "llm_reason": "Stated in D1.",
        "results": [
            {
                "name": "SC-3",
                "passed": False,
                "cap": 70,
                "detail": "amounts not from live data: 950",
            }
        ],
    }
    assert entry.sources == [{"id": "D1", "kind": "document", "chunk_id": 7}]
    assert entry.fallback_reason == "low_confidence"
    assert (entry.session_id, entry.client_hash) == ("s1", "c1")
    assert (entry.model, entry.latency_ms, entry.created_at) == ("groq:test", 1200, NOW)


def test_checks_json_empty_when_llm_not_reached() -> None:
    assert checks_json(result(checks=(), reason=None)) is None


# --- Choosing a group -----------------------------------------------------------------------


def test_choose_group_first_same_entities_above_threshold() -> None:
    ebc = candidate("How much is the EBC trek?", 0.95)
    abc = candidate("What is the price of Annapurna Base Camp?", 0.80)
    chosen = choose_group(
        "How much is the ABC trek?", [abc, ebc], threshold=0.75, entities=ENTITIES
    )
    assert chosen == abc


def test_choose_group_none_below_threshold() -> None:
    near = candidate("How much is the ABC trek per person?", 0.74)
    assert choose_group("How much is ABC?", [near], threshold=0.75, entities=ENTITIES) is None


@pytest.mark.parametrize(
    "other",
    [
        "How much is the EBC trek?",  # conflict
        "How much is a trek?",  # subset: one side names no entity
    ],
)
def test_choose_group_needs_same_entities(other: str) -> None:
    c = candidate(other, 0.99)
    assert choose_group("How much is the ABC trek?", [c], threshold=0.75, entities=ENTITIES) is None


# --- Review status --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("current", "review", "verified", "expected"),
    [
        (None, True, False, "needs_review"),
        (None, False, False, "no_action"),
        ("no_action", True, False, "needs_review"),
        ("no_action", False, False, "no_action"),
        ("needs_review", False, False, "needs_review"),  # an answer at 100 doesn't clear it
        ("out_of_scope", True, False, "out_of_scope"),
        ("out_of_scope", False, True, "out_of_scope"),
        ("approved", True, True, "approved"),
        ("approved", True, False, "needs_review"),  # its verified answer was retired
        ("approved", False, False, "approved"),
        ("needs_review", True, True, "needs_review"),  # e.g. thumbs down stays in the queue
    ],
)
def test_review_status(
    current: ReviewStatus | None, review: bool, verified: bool, expected: ReviewStatus
) -> None:
    assert review_status(current, needs_review=review, has_active_verified=verified) == expected


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, False),
        ({"outcome": "verified", "llm_confidence": None}, False),
        ({"outcome": "fallback", "final_confidence": 90}, True),
        ({"outcome": "fallback", "final_confidence": None, "llm_confidence": None}, True),
        ({"outcome": "clarified", "final_confidence": 40}, True),
        ({"outcome": "error", "final_confidence": None}, False),
    ],
)
def test_needs_review(changes: dict[str, Any], expected: bool) -> None:
    assert needs_review(result(**changes)) is expected


def test_latest_answer_prefers_draft_and_counts_no_confidence_as_0() -> None:
    latest = latest_answer(below_100(final_confidence=None), 12)
    assert latest.answer == "The ABC trek costs USD 950."
    assert latest.confidence == 0
    assert (latest.log_id, latest.outcome, latest.asked_at) == (12, "fallback", NOW)

    verified = result(outcome="verified", draft_answer=None, answer_shown="It costs USD 950.")
    assert latest_answer(verified, 1).answer == "It costs USD 950."


# --- log_result with the fake repos ---------------------------------------------------------


async def log(repos: FakeRepo, r: PipelineResult) -> None:
    await log_result(r, repos=repos, settings=SETTINGS, entities=ENTITIES)


async def test_first_question_creates_a_group_and_links_the_row() -> None:
    repos = FakeRepo()
    r = below_100()

    await log(repos, r)

    [(log_id, entry)] = repos.question_log.entries.items()
    assert entry.public_id == r.public_id
    group_id = repos.question_log.group_ids[log_id]
    group = await repos.question_groups.get(group_id)
    assert group is not None
    assert group.canonical_question == "How much is the ABC trek?"
    assert group.ask_count == 1
    assert (group.first_asked, group.last_asked) == (NOW, NOW)
    assert group.latest_log_id == log_id
    assert group.latest_answer == "The ABC trek costs USD 950."
    assert (group.latest_confidence, group.latest_outcome) == (70, "fallback")
    assert group.review_status == "needs_review"


async def test_same_question_again_joins_and_updates_latest() -> None:
    repos = FakeRepo()
    await log(repos, below_100())
    later = NOW + timedelta(hours=2)
    await log(repos, result(created_at=later))

    groups = list(repos.question_groups.groups.values())
    assert len(groups) == 1
    [group] = groups
    assert group.ask_count == 2
    assert group.last_asked == later
    assert (group.latest_confidence, group.latest_outcome) == (100, "answered")
    assert group.latest_answer == "The ABC trek is 10 days."
    assert group.latest_log_id == 2
    assert group.review_status == "needs_review"  # still waiting for the owner
    assert set(repos.question_log.group_ids.values()) == {group.id}


async def test_abc_and_ebc_never_share_a_group() -> None:
    repos = FakeRepo()
    await log(repos, below_100("How much is the ABC trek?"))
    await log(repos, below_100("How much is the EBC trek?"))
    questions = sorted(g.canonical_question for g in repos.question_groups.groups.values())
    assert questions == ["How much is the ABC trek?", "How much is the EBC trek?"]


async def test_answered_new_group_is_no_action() -> None:
    repos = FakeRepo()
    await log(repos, result())
    [group] = repos.question_groups.groups.values()
    assert group.review_status == "no_action"


async def test_out_of_scope_group_stays_out_of_scope() -> None:
    repos = FakeRepo()
    q = "Do you organise K2 expeditions?"
    repos.question_groups.add(
        FakeQuestionGroup(q, 3, "out_of_scope", NOW, embedding=EMBED.vector(q))
    )
    await log(repos, below_100(q))
    [group] = repos.question_groups.groups.values()
    assert (group.review_status, group.ask_count) == ("out_of_scope", 4)


async def test_approved_group_with_active_verified_answer_stays_approved() -> None:
    repos = FakeRepo()
    q = "How long is the ABC trek?"
    group_id = uuid.uuid4()
    repos.question_groups.add(
        FakeQuestionGroup(q, 2, "approved", NOW, id=group_id, embedding=EMBED.vector(q))
    )
    await repos.verified.create(NewVerifiedAnswer(q, "10 days.", EMBED.vector(q), group_id))

    await log(repos, below_100(q))

    group = repos.question_groups.groups[group_id]
    assert (group.review_status, group.ask_count, group.latest_confidence) == ("approved", 3, 70)


async def test_status_changed_by_admin_meanwhile_is_kept() -> None:
    repos = FakeRepo()
    q = "Is wifi available on the trek?"
    group_id = uuid.uuid4()
    repos.question_groups.add(
        FakeQuestionGroup(q, 1, "no_action", NOW, id=group_id, embedding=EMBED.vector(q))
    )
    [seen] = await repos.question_groups.nearest(EMBED.vector(q), limit=1)
    groups = repos.question_groups
    groups.groups[group_id] = dataclasses.replace(groups.groups[group_id], review_status="approved")

    latest = latest_answer(below_100(q), 1)
    await groups.record_ask(
        group_id, latest, seen_status=seen.review_status, new_status="needs_review"
    )

    assert groups.groups[group_id].review_status == "approved"
    assert groups.groups[group_id].ask_count == 2


async def test_without_embedding_only_the_row_is_logged() -> None:
    repos = FakeRepo()
    r = result(
        outcome="rate_limited",
        reply=Reply("limit", "limit"),
        embedding=None,
        llm_confidence=None,
        final_confidence=None,
        checks=(),
        reason=None,
        draft_answer=None,
        answer_shown=None,
        log_sources=(),
        fallback_reason="session_limit",
    )
    await log(repos, r)
    assert len(repos.question_log.entries) == 1
    assert repos.question_log.group_ids == {}
    assert repos.question_groups.groups == {}


async def test_error_joins_group_without_changing_status() -> None:
    repos = FakeRepo()
    await log(repos, result())  # no_action group
    await log(repos, result(outcome="error", final_confidence=None, llm_confidence=None))
    [group] = repos.question_groups.groups.values()
    assert (group.review_status, group.ask_count, group.latest_outcome) == (
        "no_action",
        2,
        "error",
    )


async def test_logging_failure_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    repos = FakeRepo()

    async def broken(entry: object) -> int:
        raise RuntimeError("db down")

    repos.question_log.insert = broken  # type: ignore[method-assign]
    r = result()

    with caplog.at_level(logging.ERROR):
        await log(repos, r)

    assert "question logging failed" in caplog.text
    assert repos.question_groups.groups == {}


# --- Feedback (SC-4) ------------------------------------------------------------------------


async def logged(repos: FakeRepo, r: PipelineResult) -> uuid.UUID:
    """Log `r` and return the id of its group."""
    await log(repos, r)
    log_id = max(repos.question_log.entries)
    return repos.question_log.group_ids[log_id]


async def vote(repos: FakeRepo, r: PipelineResult, value: Literal[1, -1], **kw: Any) -> bool:
    clock = kw.pop("clock", FixedClock())
    return await record_feedback(r.public_id, value, repos=repos, clock=clock)


async def test_thumbs_down_puts_group_in_review_queue() -> None:
    repos = FakeRepo()
    r = result()
    group_id = await logged(repos, r)  # answered at 100 → no_action

    assert await vote(repos, r, -1)

    group = repos.question_groups.groups[group_id]
    assert group.review_status == "needs_review"
    assert group.flags == ("thumbs_down",)
    assert repos.question_log.feedback == {1: -1}


async def test_thumbs_down_on_verified_answer_reopens_approved_group() -> None:
    repos = FakeRepo()
    q = "How long is the ABC trek?"
    group_id = uuid.uuid4()
    repos.question_groups.add(
        FakeQuestionGroup(q, 2, "approved", NOW, id=group_id, embedding=EMBED.vector(q))
    )
    await repos.verified.create(NewVerifiedAnswer(q, "10 days.", EMBED.vector(q), group_id))
    r = result(q, outcome="verified", llm_confidence=None, draft_answer=None)
    await log(repos, r)

    assert await vote(repos, r, -1)

    assert repos.question_groups.groups[group_id].review_status == "needs_review"


async def test_thumbs_up_changes_nothing_but_the_row() -> None:
    repos = FakeRepo()
    r = result()
    group_id = await logged(repos, r)
    before = repos.question_groups.groups[group_id]

    assert await vote(repos, r, 1)

    assert repos.question_groups.groups[group_id] == before
    assert repos.question_log.feedback == {1: 1}


async def test_last_vote_wins_and_flag_stays() -> None:
    repos = FakeRepo()
    r = result()
    group_id = await logged(repos, r)

    await vote(repos, r, -1)
    await vote(repos, r, -1)
    await vote(repos, r, 1)

    assert repos.question_log.feedback == {1: 1}
    assert repos.question_groups.groups[group_id].flags == ("thumbs_down",)


async def test_only_answers_from_the_last_24_hours() -> None:
    repos = FakeRepo()
    r = result()
    await log(repos, r)
    clock = FixedClock(NOW + timedelta(hours=24))
    assert await vote(repos, r, 1, clock=clock)
    clock.advance(timedelta(seconds=1))
    assert not await vote(repos, r, -1, clock=clock)
    assert repos.question_log.feedback == {1: 1}


@pytest.mark.parametrize("outcome", ["fallback", "clarified", "error", "rate_limited"])
async def test_only_shown_answers_can_be_rated(outcome: str) -> None:
    repos = FakeRepo()
    r = below_100(outcome=outcome)
    group_id = await logged(repos, r) if outcome != "rate_limited" else None
    assert not await vote(repos, r, -1)
    assert repos.question_log.feedback == {}
    if group_id is not None:
        assert repos.question_groups.groups[group_id].flags == ()


async def test_unknown_log_id() -> None:
    assert not await vote(FakeRepo(), result(), -1)


async def test_thumbs_down_without_group_is_still_stored() -> None:
    repos = FakeRepo()
    r = result(embedding=None)  # logged without a group
    await log(repos, r)
    assert await vote(repos, r, -1)
    assert repos.question_log.feedback == {1: -1}
