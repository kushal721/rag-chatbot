"""question_groups: questions grouped by meaning with an ask count (FR-9).

Only what the fallback needs so far (#16): the most-asked approved groups, used as related
questions when no verified answer is close enough. The group upsert arrives with logging (#18).
"""

from typing import Protocol

from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool


class QuestionGroupsRepo(Protocol):
    async def top_approved_questions(self, *, limit: int) -> list[str]:
        """Canonical questions of `approved` groups, most asked first (then most recent)."""
        ...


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
