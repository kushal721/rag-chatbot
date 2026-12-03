"""EvalCasesRepo contract, run against both FakeEvalCasesRepo and PgEvalCasesRepo."""

import dataclasses
from collections.abc import AsyncIterator

import pytest
from psycopg import AsyncConnection
from psycopg.rows import DictRow

from app.repo.db import create_pool
from app.repo.eval_cases import EvalCaseDef, EvalCasesRepo, PgEvalCasesRepo, SeedCounts
from tests.fakes import FakeEvalCasesRepo

ALTITUDE = EvalCaseDef(
    slug="abc-max-altitude",
    question="How high is Annapurna Base Camp?",
    category="docs_fact",
    expected_outcome="answer",
    must_include=("4,130",),
)
PRICE = EvalCaseDef(
    slug="abc-price-days",
    question="How many days is the ABC trek and what does it cost?",
    category="live_data",
    expected_outcome="answer",
    must_include_any=("USD", "$"),
    must_not_include=("free",),
    live_checks=(
        {"dataset": "trek_prices", "key": "abc", "field": "days"},
        {"dataset": "trek_prices", "key": "abc", "field": "price_usd"},
    ),
)
K2 = EvalCaseDef(
    slug="k2-out-of-scope",
    question="Do you organise treks to K2?",
    category="out_of_scope",
    expected_outcome="fallback",
)


class EvalCasesRepoContract:
    """Subclasses provide a `repo` fixture."""

    async def test_first_seed_adds_everything(self, repo: EvalCasesRepo) -> None:
        assert await repo.seed_manual([ALTITUDE, PRICE]) == SeedCounts(added=2)
        assert await repo.manual_cases() == [(ALTITUDE, True), (PRICE, True)]

    async def test_seeding_again_changes_nothing(self, repo: EvalCasesRepo) -> None:
        await repo.seed_manual([ALTITUDE, PRICE])
        assert await repo.seed_manual([ALTITUDE, PRICE]) == SeedCounts(unchanged=2)

    async def test_edited_case_is_updated(self, repo: EvalCasesRepo) -> None:
        await repo.seed_manual([ALTITUDE, PRICE])
        edited = dataclasses.replace(PRICE, must_not_include=(), question="ABC price and days?")
        assert await repo.seed_manual([ALTITUDE, edited]) == SeedCounts(changed=1, unchanged=1)
        assert await repo.manual_cases() == [(ALTITUDE, True), (edited, True)]

    async def test_case_missing_from_the_file_is_retired(self, repo: EvalCasesRepo) -> None:
        await repo.seed_manual([ALTITUDE, PRICE])
        assert await repo.seed_manual([ALTITUDE, K2]) == SeedCounts(added=1, unchanged=1, retired=1)
        assert await repo.manual_cases() == [(ALTITUDE, True), (PRICE, False), (K2, True)]
        # Already retired: not counted again.
        assert await repo.seed_manual([ALTITUDE, K2]) == SeedCounts(unchanged=2)

    async def test_retired_case_back_in_the_file_is_active_again(self, repo: EvalCasesRepo) -> None:
        await repo.seed_manual([ALTITUDE, PRICE])
        await repo.seed_manual([ALTITUDE])
        assert await repo.seed_manual([ALTITUDE, PRICE]) == SeedCounts(changed=1, unchanged=1)
        assert await repo.manual_cases() == [(ALTITUDE, True), (PRICE, True)]

    async def test_empty_seed_retires_all(self, repo: EvalCasesRepo) -> None:
        await repo.seed_manual([ALTITUDE])
        assert await repo.seed_manual([]) == SeedCounts(retired=1)


class TestFakeEvalCasesRepo(EvalCasesRepoContract):
    @pytest.fixture
    def repo(self) -> EvalCasesRepo:
        return FakeEvalCasesRepo()


class TestPgEvalCasesRepo(EvalCasesRepoContract):
    @pytest.fixture
    async def repo(
        self, database_url: str, schema: str, db: AsyncConnection[DictRow]
    ) -> AsyncIterator[EvalCasesRepo]:
        pool = create_pool(database_url, schema=schema)
        await pool.open()
        try:
            yield PgEvalCasesRepo(pool)
        finally:
            await pool.close()

    async def test_verified_answer_cases_are_left_alone(
        self, repo: EvalCasesRepo, db: AsyncConnection[DictRow]
    ) -> None:
        await db.execute(
            "insert into eval_cases (question, category, expected_outcome, origin)"
            " values ('Approved question?', 'verified', 'answer', 'verified_answer')"
        )
        assert await repo.seed_manual([ALTITUDE]) == SeedCounts(added=1)
        assert await repo.manual_cases() == [(ALTITUDE, True)]
        cur = await db.execute("select active from eval_cases where origin = 'verified_answer'")
        assert await cur.fetchall() == [{"active": True}]
