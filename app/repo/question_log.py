"""question_log: every question, append-only and masked (FR-8, ADR-0007).

Rows are written by the background logging step (app/pipeline/logging.py) and deleted after
LOG_RETENTION_DAYS. `public_id` is the only ID that leaves the server.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.repo.settings import Json


@dataclass(frozen=True)
class NewLogEntry:
    public_id: uuid.UUID
    created_at: datetime
    session_id: str | None
    client_hash: str | None
    question_masked: str
    outcome: str
    llm_confidence: int | None
    final_confidence: int | None
    checks: Json  # {"llm_reason": ..., "results": [...]} or None
    draft_answer: str | None
    answer_shown: str | None
    sources: Json  # list of the request's sources with their D#/V#/L# IDs
    live_facts_used: Sequence[str]
    fallback_reason: str | None
    model: str | None
    latency_ms: int


@dataclass(frozen=True)
class FeedbackTarget:
    log_id: int
    group_id: uuid.UUID | None


# Only answers the user actually saw can be rated (FR-12).
SHOWN_OUTCOMES = ("answered", "verified")
OUTCOMES = ("answered", "verified", "clarified", "fallback", "error", "rate_limited")


@dataclass(frozen=True)
class LoggedQuestion:
    """One question_log row as the admin's All questions list shows it (#80)."""

    public_id: uuid.UUID
    created_at: datetime
    session_id: str | None  # the guest id: the chat's random per-browser session
    question: str  # masked
    outcome: str
    llm_confidence: int | None
    final_confidence: int | None
    answer_shown: str | None
    draft_answer: str | None
    fallback_reason: str | None
    group_id: uuid.UUID | None
    feedback: int | None


@dataclass(frozen=True)
class QuestionFilter:
    outcome: str | None = None
    session_id: str | None = None
    text: str | None = None  # case-insensitive substring of the masked question


class QuestionLogRepo(Protocol):
    async def count_questions(
        self, *, since: datetime, session_id: str | None = None, client_hash: str | None = None
    ) -> int:
        """Questions since `since` for one session or one client (give exactly one).

        `rate_limited` rows are not counted: being turned away doesn't use up the limit.
        """
        ...

    async def insert(self, entry: NewLogEntry) -> int:
        """Insert a row (no group yet) and return its internal id."""
        ...

    async def set_group(self, log_id: int, group_id: uuid.UUID) -> None: ...

    async def set_feedback(
        self, public_id: uuid.UUID, value: int, *, since: datetime
    ) -> FeedbackTarget | None:
        """Store the vote (the last one wins) on a shown answer created at or after `since`;
        None when there is no such row."""
        ...

    async def list_questions(
        self, where: QuestionFilter, *, limit: int, offset: int
    ) -> tuple[list[LoggedQuestion], int]:
        """Rows matching `where`, newest first (ties: latest inserted first), and their total."""
        ...


def _check_key(session_id: str | None, client_hash: str | None) -> None:
    if (session_id is None) == (client_hash is None):
        raise ValueError("give exactly one of session_id or client_hash")


class PgQuestionLogRepo:
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> None:
        self._pool = pool

    async def count_questions(
        self, *, since: datetime, session_id: str | None = None, client_hash: str | None = None
    ) -> int:
        _check_key(session_id, client_hash)
        async with self._pool.connection() as conn:
            if session_id is not None:
                cur = await conn.execute(
                    """
                    select count(*) as n from question_log
                    where session_id = %s and created_at >= %s and outcome <> 'rate_limited'
                    """,
                    (session_id, since),
                )
            else:
                cur = await conn.execute(
                    """
                    select count(*) as n from question_log
                    where client_hash = %s and created_at >= %s and outcome <> 'rate_limited'
                    """,
                    (client_hash, since),
                )
            row = await cur.fetchone()
        return 0 if row is None else int(row["n"])

    async def insert(self, entry: NewLogEntry) -> int:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                insert into question_log (
                  public_id, created_at, session_id, client_hash, question_masked, outcome,
                  llm_confidence, final_confidence, checks, draft_answer, answer_shown, sources,
                  live_facts_used, fallback_reason, model, latency_ms
                ) values (
                  %(public_id)s, %(created_at)s, %(session_id)s, %(client_hash)s,
                  %(question_masked)s, %(outcome)s, %(llm_confidence)s, %(final_confidence)s,
                  %(checks)s, %(draft_answer)s, %(answer_shown)s, %(sources)s,
                  %(live_facts_used)s, %(fallback_reason)s, %(model)s, %(latency_ms)s
                )
                returning id
                """,
                {
                    "public_id": entry.public_id,
                    "created_at": entry.created_at,
                    "session_id": entry.session_id,
                    "client_hash": entry.client_hash,
                    "question_masked": entry.question_masked,
                    "outcome": entry.outcome,
                    "llm_confidence": entry.llm_confidence,
                    "final_confidence": entry.final_confidence,
                    "checks": None if entry.checks is None else Jsonb(entry.checks),
                    "draft_answer": entry.draft_answer,
                    "answer_shown": entry.answer_shown,
                    "sources": None if entry.sources is None else Jsonb(entry.sources),
                    "live_facts_used": list(entry.live_facts_used),
                    "fallback_reason": entry.fallback_reason,
                    "model": entry.model,
                    "latency_ms": entry.latency_ms,
                },
            )
            row = await cur.fetchone()
        if row is None:  # pragma: no cover - insert ... returning always returns a row
            raise RuntimeError("question_log insert returned no id")
        return int(row["id"])

    async def set_group(self, log_id: int, group_id: uuid.UUID) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "update question_log set group_id = %s where id = %s", (group_id, log_id)
            )

    async def set_feedback(
        self, public_id: uuid.UUID, value: int, *, since: datetime
    ) -> FeedbackTarget | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                update question_log set feedback = %(value)s
                where public_id = %(public_id)s and created_at >= %(since)s
                  and outcome = any(%(shown)s)
                returning id, group_id
                """,
                {
                    "value": value,
                    "public_id": public_id,
                    "since": since,
                    "shown": list(SHOWN_OUTCOMES),
                },
            )
            row = await cur.fetchone()
        return None if row is None else FeedbackTarget(int(row["id"]), row["group_id"])

    async def list_questions(
        self, where: QuestionFilter, *, limit: int, offset: int
    ) -> tuple[list[LoggedQuestion], int]:
        params = {
            "outcome": where.outcome,
            "session_id": where.session_id,
            "text": where.text,
            "limit": limit,
            "offset": offset,
        }
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select public_id, created_at, session_id, question_masked, outcome,
                       llm_confidence, final_confidence, answer_shown, draft_answer,
                       fallback_reason, group_id, feedback, count(*) over () as total
                from question_log
                where (%(outcome)s::text is null or outcome = %(outcome)s)
                  and (%(session_id)s::text is null or session_id = %(session_id)s)
                  and (%(text)s::text is null
                       or strpos(lower(question_masked), lower(%(text)s)) > 0)
                order by created_at desc, id desc
                limit %(limit)s offset %(offset)s
                """,
                params,
            )
            rows = await cur.fetchall()
            if rows:
                total = int(rows[0]["total"])
            else:
                cur = await conn.execute(
                    """
                    select count(*) as n from question_log
                    where (%(outcome)s::text is null or outcome = %(outcome)s)
                      and (%(session_id)s::text is null or session_id = %(session_id)s)
                      and (%(text)s::text is null
                           or strpos(lower(question_masked), lower(%(text)s)) > 0)
                    """,
                    params,
                )
                row = await cur.fetchone()
                total = 0 if row is None else int(row["n"])
        return [
            LoggedQuestion(
                r["public_id"],
                r["created_at"],
                r["session_id"],
                r["question_masked"],
                r["outcome"],
                r["llm_confidence"],
                r["final_confidence"],
                r["answer_shown"],
                r["draft_answer"],
                r["fallback_reason"],
                r["group_id"],
                r["feedback"],
            )
            for r in rows
        ], total
