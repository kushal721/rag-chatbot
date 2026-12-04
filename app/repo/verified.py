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
from psycopg.types.json import Jsonb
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


@dataclass(frozen=True)
class Revision:
    question: str
    answer_template: str
    review_by: date | None
    embedding: Sequence[float] | None  # None = the question is unchanged: keep its embedding
    live_checks: Sequence[Mapping[str, str]]  # for the evaluation case
    approved_by: str | None = None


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

    async def list_answers(
        self, status: Status | None, *, limit: int, offset: int
    ) -> tuple[list[VerifiedAnswer], int]:
        """Versions with `status` (None = every version), needing re-check first, then the
        most recently approved; and the total."""
        ...

    async def revise(self, previous_id: uuid.UUID, edit: Revision) -> VerifiedAnswer:
        """The next version of an active answer (FR-14), in one transaction: the previous one
        becomes `superseded`; the new one keeps its group and related documents and starts
        without a re-check flag; the group and the evaluation case point to it. Raises
        NotActiveError."""
        ...

    async def retire(self, answer_id: uuid.UUID) -> VerifiedAnswer:
        """Status `retired`; an `approved` group goes back to `needs_review`; its evaluation
        case is deactivated. Raises NotActiveError."""
        ...

    async def mark_rechecked(
        self, answer_id: uuid.UUID, *, review_by: date | None
    ) -> VerifiedAnswer:
        """Clear `needs_recheck` and set `review_by` (None = no date) on an active answer.
        Raises NotActiveError."""
        ...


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

    async def list_answers(
        self, status: Status | None, *, limit: int, offset: int
    ) -> tuple[list[VerifiedAnswer], int]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, question, answer_template, version, status, supersedes_id, group_id,
                  related_document_ids, review_by, needs_recheck, recheck_reason, approved_by,
                  approved_at, count(*) over () as total
                from verified_answers
                where %(status)s::text is null or status = %(status)s
                order by needs_recheck desc, approved_at desc, id
                limit %(limit)s offset %(offset)s
                """,
                {"status": status, "limit": limit, "offset": offset},
            )
            rows = await cur.fetchall()
            if rows:
                return [_answer(r) for r in rows], int(rows[0]["total"])
            cur = await conn.execute(
                """
                select count(*) as n from verified_answers
                where %(status)s::text is null or status = %(status)s
                """,
                {"status": status},
            )
            row = await cur.fetchone()
        return [], 0 if row is None else int(row["n"])

    async def revise(self, previous_id: uuid.UUID, edit: Revision) -> VerifiedAnswer:
        async with self._pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """
                update verified_answers set status = 'superseded'
                where id = %s and status = 'active'
                returning version, group_id, related_document_ids, embedding
                """,
                (previous_id,),
            )
            old = await cur.fetchone()
            if old is None:
                raise NotActiveError(str(previous_id))
            cur = await conn.execute(
                """
                insert into verified_answers
                  (group_id, question, answer_template, version, supersedes_id, embedding,
                   related_document_ids, review_by, approved_by)
                select group_id, %(question)s, %(template)s, version + 1, id,
                  coalesce(%(embedding)s, embedding), related_document_ids, %(review_by)s,
                  %(approved_by)s
                from verified_answers where id = %(previous)s
                returning id, question, answer_template, version, status, supersedes_id,
                  group_id, related_document_ids, review_by, needs_recheck, recheck_reason,
                  approved_by, approved_at
                """,
                {
                    "question": edit.question,
                    "template": edit.answer_template,
                    "embedding": None if edit.embedding is None else Vector(list(edit.embedding)),
                    "review_by": edit.review_by,
                    "approved_by": edit.approved_by,
                    "previous": previous_id,
                },
            )
            row = await cur.fetchone()
            if row is None:  # pragma: no cover - the row was just updated
                raise RuntimeError("verified answer insert returned no row")
            new = _answer(row)
            await conn.execute(
                "update question_groups set verified_answer_id = %s where verified_answer_id = %s",
                (new.id, previous_id),
            )
            await conn.execute(
                """
                update eval_cases set verified_answer_id = %s, question = %s, live_checks = %s
                where verified_answer_id = %s
                """,
                (new.id, edit.question, Jsonb([dict(c) for c in edit.live_checks]), previous_id),
            )
        return new

    async def retire(self, answer_id: uuid.UUID) -> VerifiedAnswer:
        async with self._pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """
                update verified_answers set status = 'retired'
                where id = %s and status = 'active'
                returning id, question, answer_template, version, status, supersedes_id,
                  group_id, related_document_ids, review_by, needs_recheck, recheck_reason,
                  approved_by, approved_at
                """,
                (answer_id,),
            )
            row = await cur.fetchone()
            if row is None:
                raise NotActiveError(str(answer_id))
            retired = _answer(row)
            if retired.group_id is not None:
                await conn.execute(
                    """
                    update question_groups set review_status = 'needs_review'
                    where id = %s and review_status = 'approved'
                    """,
                    (retired.group_id,),
                )
            await conn.execute(
                "update eval_cases set active = false where verified_answer_id = %s",
                (answer_id,),
            )
        return retired

    async def mark_rechecked(
        self, answer_id: uuid.UUID, *, review_by: date | None
    ) -> VerifiedAnswer:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                update verified_answers
                set needs_recheck = false, recheck_reason = null, review_by = %s
                where id = %s and status = 'active'
                returning id, question, answer_template, version, status, supersedes_id,
                  group_id, related_document_ids, review_by, needs_recheck, recheck_reason,
                  approved_by, approved_at
                """,
                (review_by, answer_id),
            )
            row = await cur.fetchone()
        if row is None:
            raise NotActiveError(str(answer_id))
        return _answer(row)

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
