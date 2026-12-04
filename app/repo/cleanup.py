"""The daily cleanup (`POST /internal/cleanup`, NFR-4): log retention and verified answers past
their review date. Groups keep their counts and canonical question when their log rows go;
`question_groups.latest_log_id` is cleared by the foreign key (`on delete set null`)."""

from datetime import date, datetime
from typing import Protocol

from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool

# needs_recheck reason for an active verified answer whose review_by date has passed.
REVIEW_DATE_PASSED = "review_date_passed"


class CleanupRepo(Protocol):
    async def delete_logs_before(self, cutoff: datetime) -> int:
        """Delete question_log rows with created_at < cutoff; how many."""
        ...

    async def flag_review_passed(self, today: date) -> int:
        """Flag active verified answers with review_by < today that aren't flagged yet
        (`needs_recheck`, REVIEW_DATE_PASSED); how many."""
        ...


class PgCleanupRepo:
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> None:
        self._pool = pool

    async def delete_logs_before(self, cutoff: datetime) -> int:
        async with self._pool.connection() as conn:
            cur = await conn.execute("delete from question_log where created_at < %s", (cutoff,))
            return cur.rowcount

    async def flag_review_passed(self, today: date) -> int:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                update verified_answers set needs_recheck = true, recheck_reason = %s
                where status = 'active' and not needs_recheck
                  and review_by is not null and review_by < %s
                """,
                (REVIEW_DATE_PASSED, today),
            )
            return cur.rowcount
