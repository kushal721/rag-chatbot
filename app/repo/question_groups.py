"""question_groups: questions grouped by meaning with an ask count (FR-9, ADR-0007).

Which group a question joins, and the review status it leaves, are decided by pure functions
in app/pipeline/logging.py; this module only reads candidates and writes the result. The
review status is written compare-and-set, so an admin action that lands between the read
and the write is never overwritten.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from pgvector import Vector
from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool

ReviewStatus = Literal["needs_review", "approved", "out_of_scope", "no_action"]


@dataclass(frozen=True)
class QuestionGroup:
    id: uuid.UUID
    canonical_question: str
    ask_count: int
    first_asked: datetime
    last_asked: datetime
    latest_log_id: int | None
    latest_answer: str | None
    latest_confidence: int | None
    latest_outcome: str | None
    latest_answer_stale: bool
    review_status: ReviewStatus
    flags: tuple[str, ...]
    admin_note: str | None
    verified_answer_id: uuid.UUID | None
    topic: str | None


@dataclass(frozen=True)
class GroupCandidate:
    """A group near a new question, with what the join and status rules need."""

    id: uuid.UUID
    canonical_question: str
    review_status: ReviewStatus
    has_active_verified: bool  # a verified answer with this group_id is active
    similarity: float  # cosine similarity to the canonical question's embedding


@dataclass(frozen=True)
class LatestAnswer:
    """What a group shows as its latest answer (from one question_log row)."""

    log_id: int
    asked_at: datetime
    answer: str | None
    confidence: int
    outcome: str


class QuestionGroupsRepo(Protocol):
    async def top_approved_questions(self, *, limit: int) -> list[str]:
        """Canonical questions of `approved` groups, most asked first (then most recent)."""
        ...

    async def nearest(self, embedding: Sequence[float], *, limit: int) -> list[GroupCandidate]:
        """Groups by similarity of their canonical question, most similar first."""
        ...

    async def create(
        self,
        canonical_question: str,
        embedding: Sequence[float],
        latest: LatestAnswer,
        review_status: ReviewStatus,
    ) -> uuid.UUID:
        """A new group asked once, at `latest.asked_at`."""
        ...

    async def record_ask(
        self,
        group_id: uuid.UUID,
        latest: LatestAnswer,
        *,
        seen_status: ReviewStatus,
        new_status: ReviewStatus,
    ) -> None:
        """ask_count + 1, latest answer updated, stale cleared. The status becomes
        `new_status` only if it is still `seen_status`."""
        ...

    async def get(self, group_id: uuid.UUID) -> QuestionGroup | None: ...

    async def edit(
        self,
        group_id: uuid.UUID,
        *,
        canonical_question: str,
        embedding: Sequence[float] | None,
        topic: str | None,
    ) -> QuestionGroup | None:
        """Set the canonical question (with its new embedding; None keeps the embedding) and
        the topic (None clears it). The group after the edit, or None if it doesn't exist."""
        ...

    async def flag_thumbs_down(self, group_id: uuid.UUID) -> None:
        """SC-4: status `needs_review` and flag `thumbs_down`, whatever the status was."""
        ...


def group_from_row(row: Mapping[str, Any]) -> QuestionGroup:
    return QuestionGroup(
        id=row["id"],
        canonical_question=row["canonical_question"],
        ask_count=row["ask_count"],
        first_asked=row["first_asked"],
        last_asked=row["last_asked"],
        latest_log_id=row["latest_log_id"],
        latest_answer=row["latest_answer"],
        latest_confidence=row["latest_confidence"],
        latest_outcome=row["latest_outcome"],
        latest_answer_stale=row["latest_answer_stale"],
        review_status=row["review_status"],
        flags=tuple(row["flags"]),
        admin_note=row["admin_note"],
        verified_answer_id=row["verified_answer_id"],
        topic=row["topic"],
    )


def _latest(latest: LatestAnswer) -> dict[str, Any]:
    return {
        "log_id": latest.log_id,
        "at": latest.asked_at,
        "answer": latest.answer,
        "confidence": latest.confidence,
        "outcome": latest.outcome,
    }


class PgQuestionGroupsRepo:
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> None:
        self._pool = pool

    async def top_approved_questions(self, *, limit: int) -> list[str]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select canonical_question from question_groups
                where review_status = 'approved'
                order by ask_count desc, last_asked desc, id
                limit %s
                """,
                (limit,),
            )
            rows = await cur.fetchall()
        return [r["canonical_question"] for r in rows]

    async def nearest(self, embedding: Sequence[float], *, limit: int) -> list[GroupCandidate]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select g.id, g.canonical_question, g.review_status,
                  exists (
                    select 1 from verified_answers v
                    where v.group_id = g.id and v.status = 'active'
                  ) as has_active_verified,
                  1 - (g.embedding <=> %(q)s) as similarity
                from question_groups g
                order by g.embedding <=> %(q)s, g.id
                limit %(limit)s
                """,
                {"q": Vector(list(embedding)), "limit": limit},
            )
            rows = await cur.fetchall()
        return [
            GroupCandidate(
                id=r["id"],
                canonical_question=r["canonical_question"],
                review_status=r["review_status"],
                has_active_verified=r["has_active_verified"],
                similarity=float(r["similarity"]),
            )
            for r in rows
        ]

    async def create(
        self,
        canonical_question: str,
        embedding: Sequence[float],
        latest: LatestAnswer,
        review_status: ReviewStatus,
    ) -> uuid.UUID:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                insert into question_groups (
                  canonical_question, embedding, ask_count, first_asked, last_asked,
                  latest_log_id, latest_answer, latest_confidence, latest_outcome,
                  review_status
                ) values (
                  %(question)s, %(embedding)s, 1, %(at)s, %(at)s,
                  %(log_id)s, %(answer)s, %(confidence)s, %(outcome)s, %(status)s
                )
                returning id
                """,
                {
                    "question": canonical_question,
                    "embedding": Vector(list(embedding)),
                    "status": review_status,
                    **_latest(latest),
                },
            )
            row = await cur.fetchone()
        if row is None:  # pragma: no cover - insert ... returning always returns a row
            raise RuntimeError("question_groups insert returned no id")
        group_id: uuid.UUID = row["id"]
        return group_id

    async def record_ask(
        self,
        group_id: uuid.UUID,
        latest: LatestAnswer,
        *,
        seen_status: ReviewStatus,
        new_status: ReviewStatus,
    ) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                """
                update question_groups set
                  ask_count = ask_count + 1,
                  last_asked = greatest(last_asked, %(at)s),
                  latest_log_id = %(log_id)s,
                  latest_answer = %(answer)s,
                  latest_confidence = %(confidence)s,
                  latest_outcome = %(outcome)s,
                  latest_answer_stale = false,
                  review_status = case when review_status = %(seen)s then %(new)s
                                       else review_status end
                where id = %(id)s
                """,
                {"id": group_id, "seen": seen_status, "new": new_status, **_latest(latest)},
            )

    async def get(self, group_id: uuid.UUID) -> QuestionGroup | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, canonical_question, ask_count, first_asked, last_asked, latest_log_id,
                  latest_answer, latest_confidence, latest_outcome, latest_answer_stale,
                  review_status, flags, admin_note, verified_answer_id, topic
                from question_groups where id = %s
                """,
                (group_id,),
            )
            row = await cur.fetchone()
        return None if row is None else group_from_row(row)

    async def edit(
        self,
        group_id: uuid.UUID,
        *,
        canonical_question: str,
        embedding: Sequence[float] | None,
        topic: str | None,
    ) -> QuestionGroup | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                update question_groups set
                  canonical_question = %(question)s,
                  embedding = coalesce(%(embedding)s, embedding),
                  topic = %(topic)s
                where id = %(id)s
                returning id, canonical_question, ask_count, first_asked, last_asked,
                  latest_log_id, latest_answer, latest_confidence, latest_outcome,
                  latest_answer_stale, review_status, flags, admin_note, verified_answer_id,
                  topic
                """,
                {
                    "id": group_id,
                    "question": canonical_question,
                    "embedding": None if embedding is None else Vector(list(embedding)),
                    "topic": topic,
                },
            )
            row = await cur.fetchone()
        return None if row is None else group_from_row(row)

    async def flag_thumbs_down(self, group_id: uuid.UUID) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                """
                update question_groups set
                  review_status = 'needs_review',
                  flags = case when 'thumbs_down' = any(flags) then flags
                               else array_append(flags, 'thumbs_down') end
                where id = %s
                """,
                (group_id,),
            )
