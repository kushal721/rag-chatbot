"""Reads for the live report (docs/accuracy-reports.md §2): log rows of a period, groups,
review decisions and freshness counts. The maths is in `app/reports/live_report.py`."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol

from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool


@dataclass(frozen=True)
class LogRow:
    created_at: datetime
    session_id: str | None
    outcome: str
    llm_confidence: int | None
    final_confidence: int | None
    feedback: int | None  # 1 = 👍, -1 = 👎
    latency_ms: int | None
    group_id: uuid.UUID | None


@dataclass(frozen=True)
class GroupRow:
    id: uuid.UUID
    canonical_question: str
    ask_count: int
    last_asked: datetime
    review_status: str
    flags: tuple[str, ...]
    topic: str | None = None
    admin_note: str | None = None


@dataclass(frozen=True)
class ActionRow:
    group_id: uuid.UUID | None
    action: str  # approved | out_of_scope | docs_missing
    edited: bool | None  # approvals only
    created_at: datetime


@dataclass(frozen=True)
class FreshnessCounts:
    stale_group_answers: int  # groups whose latest answer used live data that changed since
    verified_to_recheck: int  # active verified answers flagged, or past review_by


class ReportsRepo(Protocol):
    async def log_between(self, start: datetime, end: datetime) -> list[LogRow]:
        """Log rows with start <= created_at < end, oldest first."""
        ...

    async def last_log(self, n: int) -> list[LogRow]:
        """The newest `n` log rows, oldest first."""
        ...

    async def groups(self, ids: Sequence[uuid.UUID]) -> list[GroupRow]: ...

    async def unanswered(self, limit: int) -> list[GroupRow]:
        """Groups still `needs_review`, most asked first."""
        ...

    async def review_actions(self, start: datetime, end: datetime) -> list[ActionRow]:
        """Review decisions with start <= created_at < end, oldest first."""
        ...

    async def freshness(self, today: date) -> FreshnessCounts: ...

    async def top_groups(self, limit: int) -> list[GroupRow]:
        """All time: most asked first."""
        ...

    async def unmet_demand(self, limit: int) -> list[GroupRow]:
        """Groups marked out of scope or flagged docs missing, most asked first."""
        ...

    async def topic_counts(self) -> dict[str | None, int]:
        """Groups per topic; None = no topic."""
        ...


def _log(row: dict[str, Any]) -> LogRow:
    return LogRow(
        created_at=row["created_at"],
        session_id=row["session_id"],
        outcome=row["outcome"],
        llm_confidence=row["llm_confidence"],
        final_confidence=row["final_confidence"],
        feedback=row["feedback"],
        latency_ms=row["latency_ms"],
        group_id=row["group_id"],
    )


def _group(row: dict[str, Any]) -> GroupRow:
    return GroupRow(
        id=row["id"],
        canonical_question=row["canonical_question"],
        ask_count=row["ask_count"],
        last_asked=row["last_asked"],
        review_status=row["review_status"],
        flags=tuple(row["flags"]),
        topic=row["topic"],
        admin_note=row["admin_note"],
    )


class PgReportsRepo:
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> None:
        self._pool = pool

    async def log_between(self, start: datetime, end: datetime) -> list[LogRow]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select created_at, session_id, outcome, llm_confidence, final_confidence,
                       feedback, latency_ms, group_id
                from question_log
                where created_at >= %s and created_at < %s
                order by created_at, id
                """,
                (start, end),
            )
            return [_log(row) for row in await cur.fetchall()]

    async def last_log(self, n: int) -> list[LogRow]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select * from (
                  select id, created_at, session_id, outcome, llm_confidence, final_confidence,
                         feedback, latency_ms, group_id
                  from question_log
                  order by created_at desc, id desc
                  limit %s
                ) newest
                order by created_at, id
                """,
                (n,),
            )
            return [_log(row) for row in await cur.fetchall()]

    async def groups(self, ids: Sequence[uuid.UUID]) -> list[GroupRow]:
        if not ids:
            return []
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, canonical_question, ask_count, last_asked, review_status, flags, topic,
                       admin_note
                from question_groups
                where id = any(%s)
                """,
                (list(ids),),
            )
            return [_group(row) for row in await cur.fetchall()]

    async def unanswered(self, limit: int) -> list[GroupRow]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, canonical_question, ask_count, last_asked, review_status, flags, topic,
                       admin_note
                from question_groups
                where review_status = 'needs_review'
                order by ask_count desc, last_asked desc, id
                limit %s
                """,
                (limit,),
            )
            return [_group(row) for row in await cur.fetchall()]

    async def review_actions(self, start: datetime, end: datetime) -> list[ActionRow]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select group_id, action, edited, created_at from review_actions
                where created_at >= %s and created_at < %s
                order by created_at, id
                """,
                (start, end),
            )
            return [
                ActionRow(r["group_id"], r["action"], r["edited"], r["created_at"])
                for r in await cur.fetchall()
            ]

    async def freshness(self, today: date) -> FreshnessCounts:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select
                  (select count(*) from question_groups where latest_answer_stale) as stale,
                  (select count(*) from verified_answers
                   where status = 'active'
                     and (needs_recheck or (review_by is not null and review_by < %s))) as recheck
                """,
                (today,),
            )
            row = await cur.fetchone()
        if row is None:  # pragma: no cover - a select without from always returns a row
            raise RuntimeError("freshness query returned nothing")
        return FreshnessCounts(int(row["stale"]), int(row["recheck"]))

    async def top_groups(self, limit: int) -> list[GroupRow]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, canonical_question, ask_count, last_asked, review_status, flags, topic,
                       admin_note
                from question_groups
                order by ask_count desc, last_asked desc, id
                limit %s
                """,
                (limit,),
            )
            return [_group(row) for row in await cur.fetchall()]

    async def unmet_demand(self, limit: int) -> list[GroupRow]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, canonical_question, ask_count, last_asked, review_status, flags, topic,
                       admin_note
                from question_groups
                where review_status = 'out_of_scope' or 'docs_missing' = any(flags)
                order by ask_count desc, last_asked desc, id
                limit %s
                """,
                (limit,),
            )
            return [_group(row) for row in await cur.fetchall()]

    async def topic_counts(self) -> dict[str | None, int]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "select topic, count(*) as n from question_groups group by topic"
            )
            return {row["topic"]: int(row["n"]) for row in await cur.fetchall()}
