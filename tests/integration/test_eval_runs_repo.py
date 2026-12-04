"""EvalRunsRepo contract on FakeEvalRunsRepo and PgEvalRunsRepo, and the test database reset."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import pytest
from psycopg import AsyncConnection, sql
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from app.repo.db import create_pool
from app.repo.documents import NewChunk, NewDocument, PgDocumentsRepo
from app.repo.eval_cases import EvalCaseDef, EvalCasesRepo, PgEvalCasesRepo
from app.repo.eval_runs import (
    KEPT_TABLES,
    EvalRun,
    EvalRunsRepo,
    NewResult,
    NewRun,
    PgEvalRunsRepo,
    PublishedResult,
    reset_for_evaluation,
)
from app.repo.live_data import DatasetDef, FieldDef, PgLiveDataRepo
from app.repo.settings import PgSettingsRepo
from app.repo.verified import NewVerifiedAnswer, PgVerifiedAnswersRepo
from tests.fakes import FakeEvalCasesRepo, FakeEvalRunsRepo

T0 = datetime(2027, 1, 9, 4, 15, tzinfo=UTC)
ALTITUDE = EvalCaseDef(
    "abc-max-altitude", "How high is ABC?", "docs_fact", "answer", must_include=("4,130",)
)
K2 = EvalCaseDef("k2-out-of-scope", "K2?", "out_of_scope", "fallback")
PRICE = EvalCaseDef(
    "abc-price",
    "ABC price?",
    "live_data",
    "answer",
    live_checks=({"dataset": "trek_prices", "key": "abc", "field": "price_usd"},),
)


def new_run(started_at: datetime = T0, model: str = "openai/gpt-oss-120b") -> NewRun:
    return NewRun(
        started_at=started_at,
        model=model,
        embedding_model="gemini-embedding-001",
        settings={"verified_direct_threshold": 0.8, "pipeline_now": "2027-01-09T10:00+05:45"},
        git_sha="abc1234",
    )


@dataclass
class Store:
    cases: EvalCasesRepo
    runs: EvalRunsRepo


class EvalRunsContract:
    """Subclasses provide a `store` fixture."""

    async def test_active_cases(self, store: Store) -> None:
        await store.cases.seed_manual([PRICE, K2, ALTITUDE])
        await store.cases.seed_manual([PRICE, ALTITUDE])
        cases = await store.runs.active_cases()
        assert [c.case for c in cases] == [ALTITUDE, PRICE]
        assert {c.origin for c in cases} == {"manual"}
        assert len({c.id for c in cases}) == 2

    async def test_run_lifecycle(self, store: Store) -> None:
        await store.cases.seed_manual([ALTITUDE, K2, PRICE])
        ids = {c.case.slug: c.id for c in await store.runs.active_cases()}
        run = await store.runs.start_run(new_run())
        assert (run.started_at, run.finished_at, run.totals) == (T0, None, None)
        assert run.settings == {
            "verified_direct_threshold": 0.8,
            "pipeline_now": "2027-01-09T10:00+05:45",
        }
        assert (run.model, run.embedding_model, run.git_sha) == (
            "openai/gpt-oss-120b",
            "gemini-embedding-001",
            "abc1234",
        )
        await store.runs.add_result(
            run.id, NewResult(ids["k2-out-of-scope"], "fallback", "correct", None, None, "x", None)
        )
        await store.runs.add_result(
            run.id,
            NewResult(ids["abc-price"], "fallback", "safe_fallback", 100, 70, "Sorry.", "draft"),
        )
        await store.runs.add_result(
            run.id,
            NewResult(ids["abc-max-altitude"], "answered", "wrong", 100, 100, "4,000 m", "miss"),
        )
        totals = {"cases": 3, "wrong_rate": 0.3333, "by_category": {"docs_fact": {"cases": 1}}}
        await store.runs.finish_run(run.id, T0 + timedelta(minutes=5), totals)

        finished = await store.runs.get_run(run.id)
        assert finished is not None
        assert finished.finished_at == T0 + timedelta(minutes=5)
        assert finished.totals == totals

        results = await store.runs.results(run.id)
        assert [(r.slug, r.verdict) for r in results] == [
            ("abc-max-altitude", "wrong"),
            ("abc-price", "safe_fallback"),
            ("k2-out-of-scope", "correct"),
        ]
        wrong = results[0]
        assert (wrong.question, wrong.category, wrong.expected_outcome) == (
            "How high is ABC?",
            "docs_fact",
            "answer",
        )
        assert (wrong.outcome, wrong.llm_confidence, wrong.final_confidence) == (
            "answered",
            100,
            100,
        )
        assert (wrong.answer, wrong.notes) == ("4,000 m", "miss")

    async def test_one_result_per_case_and_run(self, store: Store) -> None:
        await store.cases.seed_manual([K2])
        [case] = await store.runs.active_cases()
        run = await store.runs.start_run(new_run())
        result = NewResult(case.id, "fallback", "correct", None, None, None, None)
        await store.runs.add_result(run.id, result)
        with pytest.raises(Exception):  # noqa: B017 - fake and Postgres raise differently
            await store.runs.add_result(run.id, result)

    async def test_list_and_previous(self, store: Store) -> None:
        first = await store.runs.start_run(new_run(T0))
        await store.runs.finish_run(first.id, T0 + timedelta(minutes=1), {"cases": 1})
        unfinished = await store.runs.start_run(new_run(T0 + timedelta(days=1)))
        third = await store.runs.start_run(new_run(T0 + timedelta(days=2)))

        runs, total = await store.runs.list_runs(limit=2, offset=0)
        assert total == 3
        assert [r.id for r in runs] == [third.id, unfinished.id]
        runs, _ = await store.runs.list_runs(limit=2, offset=2)
        assert [r.id for r in runs] == [first.id]

        previous = await store.runs.previous_run(third.id)
        assert previous is not None and previous.id == first.id  # skips the unfinished run
        assert await store.runs.previous_run(first.id) is None
        assert await store.runs.previous_run(uuid.uuid4()) is None
        assert await store.runs.get_run(uuid.uuid4()) is None
        assert await store.runs.results(first.id) == []

    async def test_publish(self, store: Store) -> None:
        await store.cases.seed_manual([ALTITUDE])
        run = EvalRun(
            uuid.uuid4(),
            T0,
            T0 + timedelta(minutes=3),
            "groq:m",
            "gemini-embedding-001",
            {"filter": None},
            "abc1234",
            {"cases": 2, "wrong": 1},
        )
        results = [
            PublishedResult(ALTITUDE, "answered", "wrong", 100, 100, "4,000 m", "missing"),
            PublishedResult(PRICE, "fallback", "safe_fallback", 100, 70, "Sorry.", None),
        ]
        assert await store.runs.publish(run, results) is True
        assert await store.runs.get_run(run.id) == run
        stored = await store.runs.results(run.id)
        assert [(r.slug, r.verdict, r.answer) for r in stored] == [
            ("abc-max-altitude", "wrong", "4,000 m"),
            ("abc-price", "safe_fallback", "Sorry."),
        ]
        # The existing case was reused; the missing one was added as an active manual case.
        assert [c.case.slug for c in await store.runs.active_cases()] == [
            "abc-max-altitude",
            "abc-price",
        ]
        assert await store.runs.publish(run, results) is False
        assert len(await store.runs.results(run.id)) == 2


class TestFakeEvalRuns(EvalRunsContract):
    @pytest.fixture
    def store(self) -> Store:
        cases = FakeEvalCasesRepo()
        return Store(cases, FakeEvalRunsRepo(cases))


class TestPgEvalRuns(EvalRunsContract):
    @pytest.fixture
    async def pool_url(
        self, database_url: str, schema: str, db: AsyncConnection[DictRow]
    ) -> AsyncIterator[tuple[str, str]]:
        yield database_url, schema

    @pytest.fixture
    async def store(self, pool_url: tuple[str, str]) -> AsyncIterator[Store]:
        pool = create_pool(pool_url[0], schema=pool_url[1])
        await pool.open()
        try:
            yield Store(PgEvalCasesRepo(pool), PgEvalRunsRepo(pool))
        finally:
            await pool.close()

    async def test_cases_from_approval_come_last_with_a_label(
        self, store: Store, db: AsyncConnection[DictRow]
    ) -> None:
        await store.cases.seed_manual([K2])
        cur = await db.execute(
            "insert into eval_cases (question, expected_outcome, origin, live_checks)"
            " values ('Approved?', 'answer', 'verified_answer', %s) returning id",
            (Jsonb([{"dataset": "offers", "key": "group4", "field": "discount_percent"}]),),
        )
        row = await cur.fetchone()
        assert row is not None
        cases = await store.runs.active_cases()
        assert [c.origin for c in cases] == ["manual", "verified_answer"]
        approved = cases[1]
        assert approved.case.slug == f"verified-{row['id'].hex[:8]}"
        assert approved.case.category == "verified"
        assert approved.case.live_checks == (
            {"dataset": "offers", "key": "group4", "field": "discount_percent"},
        )


# --- reset_for_evaluation -----------------------------------------------------------------------

EMPTIED = {
    "documents",
    "chunks",
    "question_groups",
    "verified_answers",
    "question_log",
    "live_datasets",
    "live_facts",
    "live_fact_history",
    "sheet_sync_log",
    "settings",
    "review_actions",
}


async def _tables(db: AsyncConnection[DictRow], schema: str) -> set[str]:
    cur = await db.execute(
        "select table_name from information_schema.tables"
        " where table_schema = %s and table_type = 'BASE TABLE'",
        (schema,),
    )
    return {row["table_name"] for row in await cur.fetchall()}


async def _count(db: AsyncConnection[DictRow], table: str) -> int:
    cur = await db.execute(sql.SQL("select count(*) as n from {}").format(sql.Identifier(table)))
    row = await cur.fetchone()
    assert row is not None
    return int(row["n"])


async def test_reset_empties_everything_but_evaluation_history(
    database_url: str, schema: str, db: AsyncConnection[DictRow]
) -> None:
    # A new table must be added to the reset (or to KEPT_TABLES) deliberately.
    assert await _tables(db, schema) == EMPTIED | set(KEPT_TABLES)

    pool = create_pool(database_url, schema=schema)
    await pool.open()
    try:
        await PgSettingsRepo(pool).set("bot_enabled", False)
        live = PgLiveDataRepo(pool)
        await live.create_dataset(
            DatasetDef("trek_prices", "Prices", "key", (FieldDef("price_usd", "money"),))
        )
        await live.upsert_fact("trek_prices", "abc", {"price_usd": 950}, "seed")
        documents = PgDocumentsRepo(pool)
        await documents.store_version(
            NewDocument("abc-trek", "ABC", "abc.md", "text/markdown", date(2026, 12, 1), None, "h"),
            [NewChunk(0, "ABC is 4,130 m.", None, None, None, [1.0] + [0.0] * 767)],
        )
        answer = await PgVerifiedAnswersRepo(pool).create(
            NewVerifiedAnswer(
                "ABC price?", "{trek_prices.price_usd:abc|usd}", [0.0, 1.0] + [0.0] * 766
            )
        )
        await db.execute(
            "insert into eval_cases (question, expected_outcome, origin, verified_answer_id)"
            " values ('ABC price?', 'answer', 'verified_answer', %s)",
            (answer.id,),
        )
        await PgEvalCasesRepo(pool).seed_manual([K2])
        runs = PgEvalRunsRepo(pool)
        [manual, _] = await runs.active_cases()
        run = await runs.start_run(new_run())
        await runs.add_result(
            run.id, NewResult(manual.id, "fallback", "correct", None, None, None, None)
        )
    finally:
        await pool.close()

    await reset_for_evaluation(db)

    for table in EMPTIED:
        assert await _count(db, table) == 0, table
    assert await _count(db, "eval_cases") == 2
    assert await _count(db, "eval_runs") == 1
    assert await _count(db, "eval_results") == 1
    assert await _count(db, "schema_migrations") >= 1
    cur = await db.execute(
        "select verified_answer_id from eval_cases where origin = 'verified_answer'"
    )
    assert await cur.fetchall() == [{"verified_answer_id": None}]
