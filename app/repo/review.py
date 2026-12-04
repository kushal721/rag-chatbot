"""Admin review queue and actions (FR-10, FR-11; docs/answer-pipeline.md section 4).

Lists read `question_groups` with what the latest `question_log` row says; actions write the
group's review status. Approval is one transaction: verified answer v1 (embedding = the
group's canonical-question embedding), group `approved`, evaluation case.

Every action clears the `thumbs_down` flag: a reviewer has looked at the group.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal, Protocol

from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.repo.question_groups import QuestionGroup, ReviewStatus, group_from_row
from app.repo.verified import NewVerifiedAnswer

GroupList = Literal["unanswered", "thumbs_down"]


@dataclass(frozen=True)
class QueueItem:
    id: uuid.UUID
    canonical_question: str
    topic: str | None
    ask_count: int
    first_asked: datetime
    last_asked: datetime
    review_status: ReviewStatus
    flags: tuple[str, ...]
    admin_note: str | None
    latest_confidence: int | None
    latest_outcome: str | None
    fallback_reason: str | None  # from the latest log row


@dataclass(frozen=True)
class RecheckItem:
    verified_answer_id: uuid.UUID
    question: str
    version: int
    group_id: uuid.UUID | None
    needs_recheck: bool
    recheck_reason: str | None
    review_by: date | None


@dataclass(frozen=True)
class LogDetail:
    """The parts of a question_log row a reviewer reads."""

    created_at: datetime
    outcome: str
    llm_confidence: int | None
    final_confidence: int | None
    checks: Mapping[str, Any] | None
    draft_answer: str | None
    answer_shown: str | None
    sources: Sequence[Mapping[str, Any]]
    live_facts_used: tuple[str, ...]
    fallback_reason: str | None
    model: str | None


@dataclass(frozen=True)
class AskedQuestion:
    asked_at: datetime
    question: str  # masked
    outcome: str
    confidence: int | None


@dataclass(frozen=True)
class GroupDetail:
    group: QuestionGroup
    latest: LogDetail | None
    recent: list[AskedQuestion]


@dataclass(frozen=True)
class NewEvalCase:
    question: str
    live_checks: Sequence[Mapping[str, str]]  # [{dataset, key, field}]
    category: str = "verified"
    expected_outcome: str = "answer"


ReviewAction = Literal["approved", "out_of_scope", "docs_missing"]


class AlreadyApprovedError(Exception):
    """The group already has an active verified answer; edit that one instead."""


class ReviewRepo(Protocol):
    async def groups(
        self, which: GroupList, *, limit: int, offset: int
    ) -> tuple[list[QueueItem], int]:
        """Unanswered: latest confidence < 100 and `needs_review`, most asked first.
        Thumbs down: flagged `thumbs_down`, most recently asked first. Also the total."""
        ...

    async def recheck(
        self, *, today: date, limit: int, offset: int
    ) -> tuple[list[RecheckItem], int]:
        """Active verified answers with `needs_recheck` or `review_by` before `today`."""
        ...

    async def group_detail(self, group_id: uuid.UUID, *, recent: int) -> GroupDetail | None: ...

    async def approve(
        self,
        group_id: uuid.UUID,
        answer: NewVerifiedAnswer,
        case: NewEvalCase,
        *,
        edited: bool,
        at: datetime,
    ) -> uuid.UUID | None:
        """Verified answer v1 + group `approved` + eval case + a `review_actions` row (`edited`:
        the admin changed the draft); the verified answer's id, or
        None if the group doesn't exist. `answer.embedding` is ignored (the group's is used).
        Raises AlreadyApprovedError."""
        ...

    async def mark_out_of_scope(
        self, group_id: uuid.UUID, note: str | None, *, at: datetime
    ) -> bool:
        """Status `out_of_scope` and the note, recorded in `review_actions`. False if no such
        group."""
        ...

    async def mark_docs_missing(self, group_id: uuid.UUID, note: str, *, at: datetime) -> bool:
        """Status `needs_review`, flag `docs_missing`, the note, recorded in `review_actions`.
        False if no such group."""
        ...


_LIST_COLUMNS = """
  select g.id, g.canonical_question, g.topic, g.ask_count, g.first_asked, g.last_asked,
    g.review_status, g.flags, g.admin_note, g.latest_confidence, g.latest_outcome,
    l.fallback_reason, count(*) over () as total
  from question_groups g
  left join question_log l on l.id = g.latest_log_id
"""

_LISTS: dict[GroupList, tuple[str, str]] = {
    "unanswered": (
        _LIST_COLUMNS
        + """
        where g.review_status = 'needs_review' and g.latest_confidence < 100
        order by g.ask_count desc, g.last_asked desc, g.id
        limit %s offset %s
        """,
        """
        select count(*) as n from question_groups
        where review_status = 'needs_review' and latest_confidence < 100
        """,
    ),
    "thumbs_down": (
        _LIST_COLUMNS
        + """
        where 'thumbs_down' = any(g.flags)
        order by g.last_asked desc, g.id
        limit %s offset %s
        """,
        "select count(*) as n from question_groups where 'thumbs_down' = any(flags)",
    ),
}


def _item(row: Mapping[str, Any]) -> QueueItem:
    return QueueItem(
        id=row["id"],
        canonical_question=row["canonical_question"],
        topic=row["topic"],
        ask_count=row["ask_count"],
        first_asked=row["first_asked"],
        last_asked=row["last_asked"],
        review_status=row["review_status"],
        flags=tuple(row["flags"]),
        admin_note=row["admin_note"],
        latest_confidence=row["latest_confidence"],
        latest_outcome=row["latest_outcome"],
        fallback_reason=row["fallback_reason"],
    )


class PgReviewRepo:
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> None:
        self._pool = pool

    async def groups(
        self, which: GroupList, *, limit: int, offset: int
    ) -> tuple[list[QueueItem], int]:
        page_query, count_query = _LISTS[which]
        async with self._pool.connection() as conn:
            cur = await conn.execute(page_query, (limit, offset))
            rows = await cur.fetchall()
            if rows:
                return [_item(r) for r in rows], int(rows[0]["total"])
            cur = await conn.execute(count_query)  # past the last page
            row = await cur.fetchone()
        return [], 0 if row is None else int(row["n"])

    async def recheck(
        self, *, today: date, limit: int, offset: int
    ) -> tuple[list[RecheckItem], int]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, question, version, group_id, needs_recheck, recheck_reason,
                  review_by, count(*) over () as total
                from verified_answers
                where status = 'active' and (needs_recheck or review_by < %(today)s)
                order by needs_recheck desc, review_by nulls last, approved_at, id
                limit %(limit)s offset %(offset)s
                """,
                {"today": today, "limit": limit, "offset": offset},
            )
            rows = await cur.fetchall()
            if not rows:  # none, or past the last page
                cur = await conn.execute(
                    """
                    select count(*) as n from verified_answers
                    where status = 'active' and (needs_recheck or review_by < %s)
                    """,
                    (today,),
                )
                row = await cur.fetchone()
                return [], 0 if row is None else int(row["n"])
        items = [
            RecheckItem(
                verified_answer_id=r["id"],
                question=r["question"],
                version=r["version"],
                group_id=r["group_id"],
                needs_recheck=r["needs_recheck"],
                recheck_reason=r["recheck_reason"],
                review_by=r["review_by"],
            )
            for r in rows
        ]
        return items, int(rows[0]["total"])

    async def group_detail(self, group_id: uuid.UUID, *, recent: int) -> GroupDetail | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, canonical_question, ask_count, first_asked, last_asked,
                  latest_log_id, latest_answer, latest_confidence, latest_outcome,
                  latest_answer_stale, review_status, flags, admin_note, verified_answer_id,
                  topic
                from question_groups where id = %s
                """,
                (group_id,),
            )
            row = await cur.fetchone()
            if row is None:
                return None
            group = group_from_row(row)
            latest = None
            if group.latest_log_id is not None:
                cur = await conn.execute(
                    """
                    select created_at, outcome, llm_confidence, final_confidence, checks,
                      draft_answer, answer_shown, sources, live_facts_used, fallback_reason,
                      model
                    from question_log where id = %s
                    """,
                    (group.latest_log_id,),
                )
                log = await cur.fetchone()
                if log is not None:
                    latest = LogDetail(
                        created_at=log["created_at"],
                        outcome=log["outcome"],
                        llm_confidence=log["llm_confidence"],
                        final_confidence=log["final_confidence"],
                        checks=log["checks"],
                        draft_answer=log["draft_answer"],
                        answer_shown=log["answer_shown"],
                        sources=log["sources"] or [],
                        live_facts_used=tuple(log["live_facts_used"]),
                        fallback_reason=log["fallback_reason"],
                        model=log["model"],
                    )
            cur = await conn.execute(
                """
                select created_at, question_masked, outcome, final_confidence
                from question_log where group_id = %s
                order by created_at desc, id desc
                limit %s
                """,
                (group_id, recent),
            )
            asked = [
                AskedQuestion(
                    r["created_at"], r["question_masked"], r["outcome"], r["final_confidence"]
                )
                for r in await cur.fetchall()
            ]
        return GroupDetail(group, latest, asked)

    async def approve(
        self,
        group_id: uuid.UUID,
        answer: NewVerifiedAnswer,
        case: NewEvalCase,
        *,
        edited: bool,
        at: datetime,
    ) -> uuid.UUID | None:
        async with self._pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "select id from question_groups where id = %s for update", (group_id,)
            )
            if await cur.fetchone() is None:
                return None
            cur = await conn.execute(
                """
                select exists (
                  select 1 from verified_answers where group_id = %s and status = 'active'
                ) as has_active
                """,
                (group_id,),
            )
            row = await cur.fetchone()
            if row is not None and row["has_active"]:
                raise AlreadyApprovedError(str(group_id))
            cur = await conn.execute(
                """
                insert into verified_answers
                  (group_id, question, answer_template, version, embedding,
                   related_document_ids, review_by, approved_by)
                select g.id, %s, %s, 1, g.embedding, %s, %s, %s
                from question_groups g where g.id = %s
                returning id
                """,
                (
                    answer.question,
                    answer.answer_template,
                    list(answer.related_document_ids),
                    answer.review_by,
                    answer.approved_by,
                    group_id,
                ),
            )
            inserted = await cur.fetchone()
            if inserted is None:  # pragma: no cover - the group row is locked above
                raise RuntimeError("verified answer insert returned no row")
            verified_id: uuid.UUID = inserted["id"]
            await conn.execute(
                """
                update question_groups set
                  review_status = 'approved',
                  verified_answer_id = %s,
                  flags = array_remove(array_remove(flags, 'thumbs_down'), 'docs_missing')
                where id = %s
                """,
                (verified_id, group_id),
            )
            await conn.execute(
                """
                insert into eval_cases
                  (question, category, expected_outcome, live_checks, origin, verified_answer_id)
                values (%s, %s, %s, %s, 'verified_answer', %s)
                """,
                (
                    case.question,
                    case.category,
                    case.expected_outcome,
                    Jsonb([dict(c) for c in case.live_checks]),
                    verified_id,
                ),
            )
            await _record(conn, group_id, "approved", edited, at)
        return verified_id

    async def mark_out_of_scope(
        self, group_id: uuid.UUID, note: str | None, *, at: datetime
    ) -> bool:
        async with self._pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """
                update question_groups set
                  review_status = 'out_of_scope',
                  admin_note = %s,
                  flags = array_remove(flags, 'thumbs_down')
                where id = %s
                returning id
                """,
                (note, group_id),
            )
            if await cur.fetchone() is None:
                return False
            await _record(conn, group_id, "out_of_scope", None, at)
            return True

    async def mark_docs_missing(self, group_id: uuid.UUID, note: str, *, at: datetime) -> bool:
        async with self._pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """
                update question_groups set
                  review_status = 'needs_review',
                  admin_note = %s,
                  flags = case when 'docs_missing' = any(flags)
                               then array_remove(flags, 'thumbs_down')
                               else array_append(array_remove(flags, 'thumbs_down'),
                                                 'docs_missing') end
                where id = %s
                returning id
                """,
                (note, group_id),
            )
            if await cur.fetchone() is None:
                return False
            await _record(conn, group_id, "docs_missing", None, at)
            return True


async def _record(
    conn: AsyncConnection[DictRow],
    group_id: uuid.UUID,
    action: ReviewAction,
    edited: bool | None,
    at: datetime,
) -> None:
    await conn.execute(
        "insert into review_actions (group_id, action, edited, created_at) values (%s, %s, %s, %s)",
        (group_id, action, edited, at),
    )
