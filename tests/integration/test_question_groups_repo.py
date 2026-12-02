"""QuestionGroupsRepo contract on the fake and on Postgres (same tests for both)."""

from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta

import pytest
from psycopg import AsyncConnection
from psycopg.rows import DictRow

from app.repo.db import create_pool
from app.repo.question_groups import PgQuestionGroupsRepo, QuestionGroupsRepo
from tests.fakes import KATHMANDU, FakeQuestionGroup, FakeQuestionGroupsRepo

NOW = datetime(2027, 1, 9, 10, 0, tzinfo=KATHMANDU)
AddGroup = Callable[[FakeQuestionGroup], Awaitable[None]]


class QuestionGroupsContract:
    """Subclasses provide `repo` and `add_group` fixtures."""

    async def test_only_approved_most_asked_first(
        self, repo: QuestionGroupsRepo, add_group: AddGroup
    ) -> None:
        await add_group(FakeQuestionGroup("Refund policy?", 3, "approved", NOW))
        await add_group(FakeQuestionGroup("K2 treks?", 50, "out_of_scope", NOW))
        await add_group(FakeQuestionGroup("Wifi on the trek?", 40, "needs_review", NOW))
        await add_group(FakeQuestionGroup("ABC length?", 9, "approved", NOW))
        await add_group(FakeQuestionGroup("Old one", 1, "no_action", NOW))
        assert await repo.top_approved_questions(limit=5) == ["ABC length?", "Refund policy?"]

    async def test_ties_most_recent_first_and_limit(
        self, repo: QuestionGroupsRepo, add_group: AddGroup
    ) -> None:
        await add_group(FakeQuestionGroup("older", 2, "approved", NOW - timedelta(days=1)))
        await add_group(FakeQuestionGroup("newer", 2, "approved", NOW))
        await add_group(FakeQuestionGroup("rare", 1, "approved", NOW))
        assert await repo.top_approved_questions(limit=2) == ["newer", "older"]

    async def test_empty(self, repo: QuestionGroupsRepo) -> None:
        assert await repo.top_approved_questions(limit=3) == []


class TestFakeQuestionGroupsRepo(QuestionGroupsContract):
    @pytest.fixture
    def fake(self) -> FakeQuestionGroupsRepo:
        return FakeQuestionGroupsRepo()

    @pytest.fixture
    def repo(self, fake: FakeQuestionGroupsRepo) -> QuestionGroupsRepo:
        return fake

    @pytest.fixture
    def add_group(self, fake: FakeQuestionGroupsRepo) -> AddGroup:
        async def add(group: FakeQuestionGroup) -> None:
            fake.add(group)

        return add


class TestPgQuestionGroupsRepo(QuestionGroupsContract):
    @pytest.fixture
    async def repo(
        self, database_url: str, schema: str, db: AsyncConnection[DictRow]
    ) -> AsyncIterator[QuestionGroupsRepo]:
        pool = create_pool(database_url, schema=schema)
        await pool.open()
        try:
            yield PgQuestionGroupsRepo(pool)
        finally:
            await pool.close()

    @pytest.fixture
    def add_group(self, db: AsyncConnection[DictRow]) -> AddGroup:
        async def add(group: FakeQuestionGroup) -> None:
            # Test-only insert until the group upsert arrives (#18).
            await db.execute(
                "insert into question_groups (id, canonical_question, embedding, ask_count, "
                "review_status, last_asked) values (%s, %s, %s::vector, %s, %s, %s)",
                (
                    group.id,
                    group.canonical_question,
                    "[" + ",".join(["0.1"] * 768) + "]",
                    group.ask_count,
                    group.review_status,
                    group.last_asked,
                ),
            )

        return add
