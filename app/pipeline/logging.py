"""Step 7: log every question and keep its group up to date (FR-8, FR-9, ADR-0007).

Runs as a background task after the reply is sent. Choosing a group and the review-status
rules are pure functions; `log_result` adds the repo calls around them and never raises: a
logging failure must not affect the user (AGENTS.md rule 12).

docs/answer-pipeline.md step 7:
1. Insert the question_log row (masked question, outcome, confidences, checks, draft, ...).
2. Join the first of the 5 nearest groups with similarity ≥ GROUP_SIMILARITY_THRESHOLD whose
   canonical question passes the entity guard as `same`; otherwise start a new group.
3. Link the log row to the group.
"""

import logging
import uuid
from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Literal

from app.clock import Clock
from app.config import Settings
from app.pipeline.answer import PipelineResult
from app.pipeline.entities import compare, extract_entities
from app.repo import Repos
from app.repo.question_groups import GroupCandidate, LatestAnswer, ReviewStatus
from app.repo.question_log import NewLogEntry
from app.repo.settings import Json

logger = logging.getLogger(__name__)

GROUP_CANDIDATES = 5
FEEDBACK_WINDOW = timedelta(hours=24)  # docs/api.md: only answers shown in the last 24 h


def checks_json(result: PipelineResult) -> Json:
    """`question_log.checks`: each check's result plus the LLM's reason for its confidence
    (the review queue shows both). None when the LLM gave no usable output."""
    if not result.checks and result.reason is None:
        return None
    return {
        "llm_reason": result.reason,
        "results": [
            {"name": c.name, "passed": c.passed, "cap": c.cap, "detail": c.detail}
            for c in result.checks
        ],
    }


def log_entry(result: PipelineResult) -> NewLogEntry:
    sources: list[Json] = [dict(s) for s in result.log_sources]
    return NewLogEntry(
        public_id=result.public_id,
        created_at=result.created_at,
        session_id=result.session_id,
        client_hash=result.client_hash,
        question_masked=result.question_masked,
        outcome=result.outcome,
        llm_confidence=result.llm_confidence,
        final_confidence=result.final_confidence,
        checks=checks_json(result),
        draft_answer=result.draft_answer,
        answer_shown=result.answer_shown,
        sources=sources,
        live_facts_used=result.live_facts_used,
        fallback_reason=result.fallback_reason,
        model=result.model,
        latency_ms=result.latency_ms,
    )


def choose_group(
    question: str,
    candidates: Sequence[GroupCandidate],
    *,
    threshold: float,
    entities: Mapping[str, Sequence[str]],
) -> GroupCandidate | None:
    """The first group, most similar first, at or above `threshold` whose canonical question
    names the same entities (ADR-0008): "ABC price?" and "EBC price?" never share a group."""
    asked = extract_entities(question, entities)
    for candidate in sorted(candidates, key=lambda c: -c.similarity):
        if candidate.similarity < threshold:
            break
        if compare(asked, extract_entities(candidate.canonical_question, entities)) == "same":
            return candidate
    return None


def needs_review(result: PipelineResult) -> bool:
    """The question didn't get an answer at confidence 100. Errors are operational, not a
    gap in the business's information, so they don't put a group in the review queue."""
    if result.outcome == "error":
        return False
    return result.final_confidence is None or result.final_confidence < 100


def review_status(
    current: ReviewStatus | None, *, needs_review: bool, has_active_verified: bool
) -> ReviewStatus:
    """The group's review status after one more question (`current` None: a new group).

    - out_of_scope stays: the owner decided the bot keeps the fallback.
    - approved with an active verified answer stays approved.
    - otherwise a question below 100 → needs_review; at 100 nothing changes.
    """
    if current is None:
        return "needs_review" if needs_review else "no_action"
    if current == "out_of_scope":
        return current
    if current == "approved" and has_active_verified:
        return current
    return "needs_review" if needs_review else current


def latest_answer(result: PipelineResult, log_id: int) -> LatestAnswer:
    """The draft when there is one (what the reviewer approves), else what was shown. A
    question that never reached the LLM counts as confidence 0, so the review queue
    (latest_confidence < 100) includes it."""
    answer = result.draft_answer if result.draft_answer is not None else result.answer_shown
    return LatestAnswer(
        log_id=log_id,
        asked_at=result.created_at,
        answer=answer,
        confidence=result.final_confidence if result.final_confidence is not None else 0,
        outcome=result.outcome,
    )


async def record_group(
    result: PipelineResult,
    log_id: int,
    *,
    repos: Repos,
    settings: Settings,
    entities: Mapping[str, Sequence[str]],
) -> uuid.UUID | None:
    """Join or create the question's group; None when there is no embedding (rate-limited, or
    the embedding failed)."""
    if result.embedding is None:
        return None
    groups = repos.question_groups
    candidates = await groups.nearest(result.embedding, limit=GROUP_CANDIDATES)
    chosen = choose_group(
        result.question_masked,
        candidates,
        threshold=settings.group_similarity_threshold,
        entities=entities,
    )
    latest = latest_answer(result, log_id)
    review = needs_review(result)
    if chosen is None:
        status = review_status(None, needs_review=review, has_active_verified=False)
        return await groups.create(result.question_masked, result.embedding, latest, status)
    status = review_status(
        chosen.review_status, needs_review=review, has_active_verified=chosen.has_active_verified
    )
    await groups.record_ask(chosen.id, latest, seen_status=chosen.review_status, new_status=status)
    return chosen.id


async def log_result(
    result: PipelineResult,
    *,
    repos: Repos,
    settings: Settings,
    entities: Mapping[str, Sequence[str]],
) -> None:
    """Background task for POST /chat. Never raises."""
    try:
        log_id = await repos.question_log.insert(log_entry(result))
        group_id = await record_group(
            result, log_id, repos=repos, settings=settings, entities=entities
        )
        if group_id is not None:
            await repos.question_log.set_group(log_id, group_id)
    except Exception as exc:
        logger.error(
            "question logging failed",
            exc_info=True,
            extra={"public_id": str(result.public_id), "error": type(exc).__name__},
        )


async def record_feedback(
    public_id: uuid.UUID, value: Literal[1, -1], *, repos: Repos, clock: Clock
) -> bool:
    """POST /feedback: store the vote on a shown answer from the last 24 h (the last vote
    wins). A 👎 puts its group in the review queue whatever its confidence (SC-4); a later 👍
    doesn't remove the flag, which only the reviewer clears. False when there is no such
    answer (unknown, too old, or not a shown answer)."""
    since = clock.now() - FEEDBACK_WINDOW
    target = await repos.question_log.set_feedback(public_id, value, since=since)
    if target is None:
        return False
    if value == -1 and target.group_id is not None:
        await repos.question_groups.flag_thumbs_down(target.group_id)
    logger.info("feedback recorded", extra={"value": value, "grouped": target.group_id is not None})
    return True
