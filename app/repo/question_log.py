"""question_log queries. Inserting rows arrives with logging (#18)."""

from datetime import datetime
from typing import Protocol

from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool


class QuestionLogRepo(Protocol):
    async def count_questions(
        self, *, since: datetime, session_id: str | None = None, client_hash: str | None = None
    ) -> int:
        """Questions since `since` for one session or one client (give exactly one).

        `rate_limited` rows are not counted: being turned away doesn't use up the limit.
        """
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
