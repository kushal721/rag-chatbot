"""Fallback, clarification, limit and error replies; related questions (FR-4, FR-5).

Every text comes from the `fallback` section of `app/business.json` with the contact details
filled in (docs/answer-pipeline.md section 5). Choosing related questions is a pure function;
`find_related` only adds the two lookups and never fails the fallback.
"""

import logging
import re
import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from app.business import BusinessConfig, normalise
from app.repo.question_groups import QuestionGroupsRepo
from app.repo.verified import VerifiedAnswersRepo, VerifiedMatch

logger = logging.getLogger(__name__)

MAX_RELATED = 3
# Verified answers fetched per lookup: enough to fill MAX_RELATED after duplicates and
# excluded answers are dropped.
_SEARCH_LIMIT = 10

ReplyType = Literal["answer", "verified", "clarification", "fallback", "limit", "error"]


@dataclass(frozen=True)
class Reply:
    """The public part of a reply (docs/api.md): never confidence, drafts or reasons."""

    type: ReplyType
    message: str
    related_questions: tuple[str, ...] = ()


def fill_contact(template: str, business: BusinessConfig) -> str:
    """Fill {whatsapp}, {email} and {office_hours} (business.json validates the names)."""
    return template.format(**business.contact.model_dump())


def fallback_reply(business: BusinessConfig, related: Sequence[str] = ()) -> Reply:
    """The apology, the contact line, then (when there are related questions) the intro that
    the UI follows with the questions themselves."""
    templates = business.fallback
    related = tuple(related[:MAX_RELATED])
    parts = [templates.message, fill_contact(templates.contact_line, business)]
    if related:
        parts.append(templates.related_intro)
    return Reply("fallback", " ".join(parts), related)


def clarification_reply(clarifying_question: str) -> Reply:
    text = clarifying_question.strip()
    if not text:
        raise ValueError("empty clarifying question")
    return Reply("clarification", text)


def limit_reply(business: BusinessConfig) -> Reply:
    return Reply("limit", fill_contact(business.fallback.limit_message, business))


def error_reply(business: BusinessConfig) -> Reply:
    return Reply("error", fill_contact(business.fallback.error_message, business))


def _key(question: str) -> str:
    """Questions that differ only in case, spacing or punctuation count as one."""
    return normalise(re.sub(r"[^\w\s]", " ", question))


def select_related(
    question: str,
    matches: Sequence[VerifiedMatch],
    groups: Sequence[str],
    *,
    min_similarity: float,
    exclude: Collection[uuid.UUID] = (),
    limit: int = MAX_RELATED,
) -> tuple[str, ...]:
    """Up to `limit` questions the bot can answer: the nearest verified answers with
    similarity ≥ `min_similarity`, else the most-asked approved groups (in the given order).

    The question being asked is never suggested, nor any answer in `exclude` (e.g. verified
    answers whose placeholders can't be filled right now).
    """
    seen = {_key(question)}

    def pick(candidates: Sequence[str]) -> tuple[str, ...]:
        chosen: list[str] = []
        for text in candidates:
            key = _key(text)
            if key and key not in seen:
                seen.add(key)
                chosen.append(text.strip())
            if len(chosen) == limit:
                break
        return tuple(chosen)

    verified = pick(
        [
            m.answer.question
            for m in matches
            if m.similarity >= min_similarity and m.answer.id not in exclude
        ]
    )
    return verified or pick(groups)


async def find_related(
    question: str,
    embedding: Sequence[float],
    *,
    verified: VerifiedAnswersRepo,
    groups: QuestionGroupsRepo,
    today: date,
    min_similarity: float,
    exclude: Collection[uuid.UUID] = (),
) -> tuple[str, ...]:
    """Related questions for a fallback. A failed lookup only means none are shown: the user
    still gets the fallback (AGENTS.md rule 12)."""
    try:
        matches = await verified.search(embedding, today=today, limit=_SEARCH_LIMIT)
        related = select_related(
            question, matches, (), min_similarity=min_similarity, exclude=exclude
        )
        if related:
            return related
        top = await groups.top_approved_questions(limit=_SEARCH_LIMIT)
        return select_related(question, (), top, min_similarity=min_similarity)
    except Exception:
        logger.warning("related questions lookup failed", exc_info=True)
        return ()


MAX_SUGGESTIONS = 4


def suggestions(
    approved: Sequence[str], starters: Sequence[str], *, limit: int = MAX_SUGGESTIONS
) -> tuple[str, ...]:
    """Starter questions for the chat UI (GET /suggestions): the most-asked approved groups
    first, then the configured `starter_questions`, without duplicates."""
    seen: set[str] = set()
    chosen: list[str] = []
    for text in (*approved, *starters):
        key = _key(text)
        if key and key not in seen:
            seen.add(key)
            chosen.append(text.strip())
        if len(chosen) == limit:
            break
    return tuple(chosen)
