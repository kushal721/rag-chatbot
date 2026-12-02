"""verified_answers: versioned answers approved by the business (FR-6, FR-14, ADR-0005).

Nothing is overwritten: an edit inserts the next version and marks the previous one
`superseded` in one transaction (AGENTS.md rule 6). Search returns active answers whose
`review_by` is empty or not yet past, most similar first.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal, Protocol

from pgvector import Vector
from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool

Status = Literal["active", "superseded", "retired"]
RECHECK_MISSING_LIVE_FIELD = "missing_live_field"


@dataclass(frozen=True)
class VerifiedAnswer:
    id: uuid.UUID
    question: str
    answer_template: str
    version: int
    status: Status
    supersedes_id: uuid.UUID | None
    group_id: uuid.UUID | None
    related_document_ids: tuple[uuid.UUID, ...]
    review_by: date | None
    needs_recheck: bool
    recheck_reason: str | None
    approved_by: str | None
    approved_at: datetime


@dataclass(frozen=True)
class NewVerifiedAnswer:
    question: str
    answer_template: str
    embedding: Sequence[float]  # of the canonical question
    group_id: uuid.UUID | None = None
    related_document_ids: tuple[uuid.UUID, ...] = ()
    review_by: date | None = None
    approved_by: str | None = None


@dataclass(frozen=True)
class VerifiedMatch:
    answer: VerifiedAnswer
    similarity: float  # cosine similarity of the question embeddings


class NotActiveError(Exception):
    """A new version was requested for an answer that isn't the active version."""


class VerifiedAnswersRepo(Protocol):
    async def search(
        self, embedding: Sequence[float], *, today: date, limit: int
    ) -> list[VerifiedMatch]:
        """Active answers with review_by empty or on/after `today`, most similar first."""
        ...

    async def create(self, answer: NewVerifiedAnswer) -> VerifiedAnswer:
        """Version 1 of a new verified answer."""
        ...

    async def new_version(
        self, previous_id: uuid.UUID, answer: NewVerifiedAnswer
    ) -> VerifiedAnswer:
        """Insert the next version and supersede `previous_id`. Raises NotActiveError."""
        ...

    async def get(self, answer_id: uuid.UUID) -> VerifiedAnswer | None: ...

    async def history(self, answer_id: uuid.UUID) -> list[VerifiedAnswer]:
        """Every version in the chain `answer_id` belongs to, oldest first."""
        ...

    async def flag_recheck(self, answer_id: uuid.UUID, reason: str) -> None: ...


def _answer(row: Mapping[str, Any]) -> VerifiedAnswer:
    return VerifiedAnswer(
        id=row["id"],
        question=row["question"],
        answer_template=row["answer_template"],
        version=row["version"],
        status=row["status"],
        supersedes_id=row["supersedes_id"],
        group_id=row["group_id"],
        related_document_ids=tuple(row["related_document_ids"]),
        review_by=row["review_by"],
        needs_recheck=row["needs_recheck"],
        recheck_reason=row["recheck_reason"],
        approved_by=row["approved_by"],
        approved_at=row["approved_at"],
    )


class PgVerifiedAnswersRepo:
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> None:
        self._pool = pool

    async def search(
        self, embedding: Sequence[float], *, today: date, limit: int
    ) -> list[VerifiedMatch]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, question, answer_template, version, status, supersedes_id, group_id,
                  related_document_ids, review_by, needs_recheck, recheck_reason, approved_by,
                  approved_at, 1 - (embedding <=> %(q)s) as similarity
                from verified_answers
                where status = 'active' and (review_by is null or review_by >= %(today)s)
                order by embedding <=> %(q)s, id
                limit %(limit)s
                """,
                {"q": Vector(list(embedding)), "today": today, "limit": limit},
            )
            rows = await cur.fetchall()
        return [VerifiedMatch(_answer(r), float(r["similarity"])) for r in rows]

    async def create(self, answer: NewVerifiedAnswer) -> VerifiedAnswer:
        async with self._pool.connection() as conn:
            return await self._insert(conn, answer, version=1, supersedes_id=None)

    async def new_version(
        self, previous_id: uuid.UUID, answer: NewVerifiedAnswer
    ) -> VerifiedAnswer:
        async with self._pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """
                update verified_answers set status = 'superseded'
                where id = %s and status = 'active'
                returning version
                """,
                (previous_id,),
            )
            row = await cur.fetchone()
            if row is None:
                raise NotActiveError(str(previous_id))
            return await self._insert(
                conn, answer, version=row["version"] + 1, supersedes_id=previous_id
            )

    async def get(self, answer_id: uuid.UUID) -> VerifiedAnswer | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, question, answer_template, version, status, supersedes_id, group_id,
                  related_document_ids, review_by, needs_recheck, recheck_reason, approved_by,
                  approved_at
                from verified_answers where id = %s
                """,
                (answer_id,),
            )
            row = await cur.fetchone()
        return None if row is None else _answer(row)

    async def history(self, answer_id: uuid.UUID) -> list[VerifiedAnswer]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                with recursive back as (
                  select id, supersedes_id from verified_answers where id = %(id)s
                  union all
                  select v.id, v.supersedes_id from verified_answers v
                  join back b on v.id = b.supersedes_id
                ),
                fwd as (
                  select id from verified_answers where id = %(id)s
                  union all
                  select v.id from verified_answers v join fwd f on v.supersedes_id = f.id
                )
                select id, question, answer_template, version, status, supersedes_id, group_id,
                  related_document_ids, review_by, needs_recheck, recheck_reason, approved_by,
                  approved_at
                from verified_answers
                where id in (select id from back union select id from fwd)
                order by version
                """,
                {"id": answer_id},
            )
            rows = await cur.fetchall()
        return [_answer(r) for r in rows]

    async def flag_recheck(self, answer_id: uuid.UUID, reason: str) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                """
                update verified_answers set needs_recheck = true, recheck_reason = %s
                where id = %s
                """,
                (reason, answer_id),
            )

    @staticmethod
    async def _insert(
        conn: AsyncConnection[DictRow],
        answer: NewVerifiedAnswer,
        *,
        version: int,
        supersedes_id: uuid.UUID | None,
    ) -> VerifiedAnswer:
        cur = await conn.execute(
            """
            insert into verified_answers
              (group_id, question, answer_template, version, supersedes_id, embedding,
               related_document_ids, review_by, approved_by)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            returning id, question, answer_template, version, status, supersedes_id, group_id,
              related_document_ids, review_by, needs_recheck, recheck_reason, approved_by,
              approved_at
            """,
            (
                answer.group_id,
                answer.question,
                answer.answer_template,
                version,
                supersedes_id,
                Vector(list(answer.embedding)),
                list(answer.related_document_ids),
                answer.review_by,
                answer.approved_by,
            ),
        )
        row = await cur.fetchone()
        if row is None:  # pragma: no cover - insert ... returning always returns a row
            raise RuntimeError("verified answer insert returned no row")
        return _answer(row)
