"""QuestionLogRepo contract on the fake and on Postgres (same tests for both)."""

from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta

import pytest
from psycopg import AsyncConnection
from psycopg.rows import DictRow

from app.repo.db import create_pool
from app.repo.question_log import PgQuestionLogRepo, QuestionLogRepo
from tests.fakes import KATHMANDU, FakeLogRow, FakeQuestionLogRepo

NOW = datetime(2027, 1, 9, 10, 0, tzinfo=KATHMANDU)
AddRow = Callable[[FakeLogRow], Awaitable[None]]


class QuestionLogContract:
    """Subclasses provide `repo` and `add_row` fixtures."""

    async def test_counts_by_session(self, repo: QuestionLogRepo, add_row: AddRow) -> None:
        await add_row(FakeLogRow(NOW, session_id="s1", client_hash="c1"))
        await add_row(FakeLogRow(NOW, session_id="s1", client_hash="c1"))
        await add_row(FakeLogRow(NOW, session_id="s2", client_hash="c1"))
        since = NOW - timedelta(hours=1)
        assert await repo.count_questions(since=since, session_id="s1") == 2
        assert await repo.count_questions(since=since, client_hash="c1") == 3
        assert await repo.count_questions(since=since, session_id="nobody") == 0

    async def test_since_is_inclusive(self, repo: QuestionLogRepo, add_row: AddRow) -> None:
        await add_row(FakeLogRow(NOW - timedelta(seconds=1), session_id="s1"))
        await add_row(FakeLogRow(NOW, session_id="s1"))
        assert await repo.count_questions(since=NOW, session_id="s1") == 1

    async def test_rate_limited_not_counted(self, repo: QuestionLogRepo, add_row: AddRow) -> None:
        await add_row(FakeLogRow(NOW, outcome="rate_limited", session_id="s1"))
        await add_row(FakeLogRow(NOW, outcome="fallback", session_id="s1"))
        assert await repo.count_questions(since=NOW, session_id="s1") == 1

    async def test_needs_exactly_one_key(self, repo: QuestionLogRepo) -> None:
        with pytest.raises(ValueError, match="exactly one"):
            await repo.count_questions(since=NOW)
        with pytest.raises(ValueError, match="exactly one"):
            await repo.count_questions(since=NOW, session_id="s", client_hash="c")


class TestFakeQuestionLogRepo(QuestionLogContract):
    @pytest.fixture
    def fake(self) -> FakeQuestionLogRepo:
        return FakeQuestionLogRepo()

    @pytest.fixture
    def repo(self, fake: FakeQuestionLogRepo) -> QuestionLogRepo:
        return fake

    @pytest.fixture
    def add_row(self, fake: FakeQuestionLogRepo) -> AddRow:
        async def add(row: FakeLogRow) -> None:
            fake.add(row)

        return add


class TestPgQuestionLogRepo(QuestionLogContract):
    @pytest.fixture
    async def repo(
        self, database_url: str, schema: str, db: AsyncConnection[DictRow]
    ) -> AsyncIterator[QuestionLogRepo]:
        pool = create_pool(database_url, schema=schema)
        await pool.open()
        try:
            yield PgQuestionLogRepo(pool)
        finally:
            await pool.close()

    @pytest.fixture
    def add_row(self, db: AsyncConnection[DictRow]) -> AddRow:
        async def add(row: FakeLogRow) -> None:
            # Test-only insert until QuestionLogRepo gains its own (#18).
            await db.execute(
                "insert into question_log (question_masked, outcome, session_id, client_hash, "
                "created_at) values ('q', %s, %s, %s, %s)",
                (row.outcome, row.session_id, row.client_hash, row.created_at),
            )

        return add
