"""LiveDataRepo contract on the fake and on Postgres (same tests for both)."""

import dataclasses
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, datetime

import pytest
from psycopg import AsyncConnection
from psycopg.rows import DictRow

from app.repo.db import create_pool
from app.repo.live_data import (
    DatasetDef,
    DatasetExistsError,
    FieldDef,
    LiveDataRepo,
    PgLiveDataRepo,
    SheetLink,
    UnknownDatasetError,
    changed_fact_ids,
)
from app.repo.question_log import NewLogEntry
from tests.fakes import (
    FakeLiveDataRepo,
    FakeQuestionGroup,
    FakeQuestionGroupsRepo,
    FakeQuestionLogRepo,
)

# A group whose latest answer used these live facts; whether a group is stale.
LoggedGroup = Callable[[Sequence[str]], Awaitable[uuid.UUID]]
IsStale = Callable[[uuid.UUID], Awaitable[bool]]

PRICES = DatasetDef(
    name="trek_prices",
    title="Trek prices",
    description="Price per trek",
    key_field="key",
    fields=(
        FieldDef("trek_name", "text", required=True),
        FieldDef("price_usd", "money", required=True, unit="USD"),
        FieldDef("days", "int", unit="days"),
    ),
)
OFFERS = DatasetDef(
    name="offers", title="Offers", key_field="key", fields=(FieldDef("title", "text"),)
)
ABC = {"trek_name": "Annapurna Base Camp", "price_usd": 950, "days": 10}


class LiveDataContract:
    """Subclasses provide `repo`, `logged_group` and `is_stale` fixtures."""

    async def test_create_and_get_dataset(self, repo: LiveDataRepo) -> None:
        created = await repo.create_dataset(PRICES)
        assert created.definition == PRICES
        assert created.source == "manual"
        assert created.last_synced_at is None
        assert await repo.get_dataset("trek_prices") == created
        assert await repo.get_dataset("missing") is None

    async def test_list_datasets_by_name(self, repo: LiveDataRepo) -> None:
        await repo.create_dataset(PRICES)
        await repo.create_dataset(OFFERS)
        assert [d.name for d in await repo.list_datasets()] == ["offers", "trek_prices"]

    async def test_duplicate_dataset_rejected(self, repo: LiveDataRepo) -> None:
        await repo.create_dataset(PRICES)
        with pytest.raises(DatasetExistsError):
            await repo.create_dataset(PRICES)

    async def test_upsert_add_change_unchanged(self, repo: LiveDataRepo) -> None:
        await repo.create_dataset(PRICES)
        assert await repo.upsert_fact("trek_prices", "abc", ABC, "seed") == "added"
        assert await repo.upsert_fact("trek_prices", "abc", ABC, "admin") == "unchanged"
        changed = {**ABC, "price_usd": 990}
        assert await repo.upsert_fact("trek_prices", "abc", changed, "admin") == "changed"

        [fact] = await repo.list_facts("trek_prices")
        assert (fact.key, dict(fact.values), fact.updated_by) == ("abc", changed, "admin")
        assert fact.updated_at.tzinfo is not None

    async def test_history_newest_first_without_unchanged(self, repo: LiveDataRepo) -> None:
        await repo.create_dataset(PRICES)
        await repo.upsert_fact("trek_prices", "abc", ABC, "seed")
        await repo.upsert_fact("trek_prices", "abc", ABC, "seed")
        await repo.upsert_fact("trek_prices", "abc", {**ABC, "price_usd": 990}, "admin")
        assert await repo.delete_fact("trek_prices", "abc", "admin") is True

        deleted, changed, added = await repo.history("trek_prices")
        assert (added.old_values, added.new_values, added.changed_by) == (None, ABC, "seed")
        assert changed.old_values == ABC
        assert changed.new_values == {**ABC, "price_usd": 990}
        assert (deleted.new_values, deleted.changed_by) == (None, "admin")
        assert len(await repo.history("trek_prices", limit=1)) == 1

    async def test_row_change_bumps_dataset_updated_at(self, repo: LiveDataRepo) -> None:
        created = await repo.create_dataset(PRICES)
        await repo.upsert_fact("trek_prices", "abc", ABC, "seed")
        dataset = await repo.get_dataset("trek_prices")
        assert dataset is not None
        assert dataset.updated_at >= created.updated_at

    async def test_facts_by_key_and_per_dataset(self, repo: LiveDataRepo) -> None:
        await repo.create_dataset(PRICES)
        await repo.create_dataset(OFFERS)
        await repo.upsert_fact("trek_prices", "ebc", {**ABC, "trek_name": "EBC"}, "seed")
        await repo.upsert_fact("trek_prices", "abc", ABC, "seed")
        await repo.upsert_fact("offers", "abc", {"title": "Not a price"}, "seed")
        assert [f.key for f in await repo.list_facts("trek_prices")] == ["abc", "ebc"]
        assert [f.key for f in await repo.list_facts("offers")] == ["abc"]

    async def test_delete_missing_row(self, repo: LiveDataRepo) -> None:
        await repo.create_dataset(PRICES)
        assert await repo.delete_fact("trek_prices", "abc", "admin") is False
        assert await repo.history("trek_prices") == []

    async def test_unknown_dataset(self, repo: LiveDataRepo) -> None:
        with pytest.raises(UnknownDatasetError):
            await repo.upsert_fact("nope", "abc", ABC, "seed")
        with pytest.raises(UnknownDatasetError):
            await repo.list_facts("nope")
        with pytest.raises(UnknownDatasetError):
            await repo.delete_fact("nope", "abc", "seed")
        with pytest.raises(UnknownDatasetError):
            await repo.history("nope")

    async def test_values_round_trip_types(self, repo: LiveDataRepo) -> None:
        await repo.create_dataset(PRICES)
        values = {"trek_name": "Nepali: नेपाल", "price_usd": 950.5, "days": 10}
        await repo.upsert_fact("trek_prices", "abc", values, "seed")
        [fact] = await repo.list_facts("trek_prices")
        assert dict(fact.values) == values
        assert isinstance(fact.values["days"], int)

    async def test_count_rows(self, repo: LiveDataRepo) -> None:
        await repo.create_dataset(PRICES)
        await repo.create_dataset(OFFERS)
        await repo.upsert_fact("trek_prices", "abc", ABC, "seed")
        await repo.upsert_fact("trek_prices", "ebc", ABC, "seed")
        assert await repo.count_rows() == {"offers": 0, "trek_prices": 2}

    async def test_change_marks_groups_that_used_it_stale(
        self, repo: LiveDataRepo, logged_group: LoggedGroup, is_stale: IsStale
    ) -> None:
        await repo.create_dataset(PRICES)
        await repo.upsert_fact("trek_prices", "abc", ABC, "seed")
        await repo.upsert_fact("trek_prices", "ebc", ABC, "seed")
        price = await logged_group(["trek_prices:abc:price_usd"])
        days = await logged_group(["trek_prices:abc:days"])
        other = await logged_group(["trek_prices:ebc:price_usd"])
        nothing = await logged_group([])

        await repo.upsert_fact("trek_prices", "abc", ABC, "admin")  # unchanged
        assert not await is_stale(price)
        await repo.upsert_fact("trek_prices", "abc", {**ABC, "price_usd": 990}, "admin")
        assert [await is_stale(g) for g in (price, days, other, nothing)] == [
            True,
            False,
            False,
            False,
        ]
        await repo.delete_fact("trek_prices", "ebc", "admin")
        assert await is_stale(other)
        assert not await is_stale(days)

    async def test_link_and_unlink_sheet(self, repo: LiveDataRepo) -> None:
        await repo.create_dataset(PRICES)
        link = SheetLink("sheet-id-1234567890abcdef", "Prices!A1:D20", {"Trek": "key"})
        linked = await repo.link_sheet("trek_prices", link)
        assert (linked.source, linked.sheet) == ("sheet", link)
        assert await repo.get_dataset("trek_prices") == linked
        unlinked = await repo.unlink_sheet("trek_prices")
        assert (unlinked.source, unlinked.sheet) == ("manual", None)
        with pytest.raises(UnknownDatasetError):
            await repo.link_sheet("nope", link)
        with pytest.raises(UnknownDatasetError):
            await repo.unlink_sheet("nope")

    async def test_sync_runs(self, repo: LiveDataRepo) -> None:
        await repo.create_dataset(PRICES)
        first = await repo.start_sync("trek_prices")
        [running] = await repo.sync_runs("trek_prices")
        assert (running.id, running.status, running.finished_at) == (first, None, None)
        errors = [{"row": 4, "column": "Price", "message": "'x' is not an amount of money"}]
        await repo.finish_sync(first, "partial", 1, 2, 3, errors)
        synced = await repo.get_dataset("trek_prices")
        assert synced is not None
        assert synced.last_sync_status == "partial"
        assert synced.last_synced_at is not None

        second = await repo.start_sync("trek_prices")
        await repo.finish_sync(
            second, "failed", 0, 0, 0, [{"row": None, "column": None, "message": "x"}]
        )
        failed = await repo.get_dataset("trek_prices")
        assert failed is not None
        assert (failed.last_sync_status, failed.last_synced_at) == ("failed", synced.last_synced_at)

        runs = await repo.sync_runs("trek_prices")
        assert [r.id for r in runs] == [second, first]
        assert (runs[1].status, runs[1].added, runs[1].changed, runs[1].removed) == (
            "partial",
            1,
            2,
            3,
        )
        assert runs[1].errors == errors
        assert runs[1].finished_at is not None
        assert len(await repo.sync_runs("trek_prices", limit=1)) == 1
        with pytest.raises(UnknownDatasetError):
            await repo.sync_runs("nope")
        with pytest.raises(UnknownDatasetError):
            await repo.start_sync("nope")


def test_changed_fact_ids() -> None:
    assert changed_fact_ids("p", "abc", ABC, {**ABC, "days": 11, "price_usd": 950}) == [
        "p:abc:days"
    ]
    assert changed_fact_ids("p", "abc", None, {"days": 1}) == ["p:abc:days"]
    assert changed_fact_ids("p", "abc", {"a": 1, "b": 2}, None) == ["p:abc:a", "p:abc:b"]
    assert changed_fact_ids("p", "abc", {"a": 1}, {"b": 1}) == ["p:abc:a", "p:abc:b"]
    assert changed_fact_ids("p", "abc", ABC, dict(ABC)) == []


def log_entry(facts: Sequence[str]) -> NewLogEntry:
    return NewLogEntry(
        public_id=uuid.uuid4(),
        created_at=datetime(2027, 1, 9, tzinfo=UTC),
        session_id=None,
        client_hash=None,
        question_masked="How much is ABC?",
        outcome="answered",
        llm_confidence=100,
        final_confidence=100,
        checks=None,
        draft_answer="USD 950",
        answer_shown="USD 950",
        sources=None,
        live_facts_used=list(facts),
        fallback_reason=None,
        model="fake",
        latency_ms=1,
    )


class TestFakeLiveDataRepo(LiveDataContract):
    @pytest.fixture
    def fake(self) -> FakeLiveDataRepo:
        fake = FakeLiveDataRepo()
        fake.groups = FakeQuestionGroupsRepo()
        fake.log = FakeQuestionLogRepo()
        return fake

    @pytest.fixture
    def repo(self, fake: FakeLiveDataRepo) -> LiveDataRepo:
        return fake

    @pytest.fixture
    def logged_group(self, fake: FakeLiveDataRepo) -> LoggedGroup:
        assert fake.groups is not None and fake.log is not None
        groups, log = fake.groups, fake.log

        async def add(facts: Sequence[str]) -> uuid.UUID:
            group = FakeQuestionGroup("How much is ABC?")
            groups.add(group)
            log_id = await log.insert(log_entry(facts))
            groups.groups[group.id] = dataclasses.replace(
                groups.groups[group.id], latest_log_id=log_id
            )
            return group.id

        return add

    @pytest.fixture
    def is_stale(self, fake: FakeLiveDataRepo) -> IsStale:
        assert fake.groups is not None
        groups = fake.groups

        async def stale(group_id: uuid.UUID) -> bool:
            return groups.groups[group_id].latest_answer_stale

        return stale


class TestPgLiveDataRepo(LiveDataContract):
    @pytest.fixture
    async def repo(
        self, database_url: str, schema: str, db: AsyncConnection[DictRow]
    ) -> AsyncIterator[LiveDataRepo]:
        pool = create_pool(database_url, schema=schema)
        await pool.open()
        try:
            yield PgLiveDataRepo(pool)
        finally:
            await pool.close()

    @pytest.fixture
    def logged_group(self, db: AsyncConnection[DictRow]) -> LoggedGroup:
        async def add(facts: Sequence[str]) -> uuid.UUID:
            # Raw inserts: this test is about change propagation, not the log or group repos.
            cur = await db.execute(
                "insert into question_log (question_masked, outcome, live_facts_used) "
                "values ('How much is ABC?', 'answered', %s) returning id",
                (list(facts),),
            )
            log = await cur.fetchone()
            assert log is not None
            vector = str([1.0] + [0.0] * 767)
            cur = await db.execute(
                "insert into question_groups (canonical_question, embedding, review_status, "
                "latest_log_id) values ('How much is ABC?', %s::vector, 'approved', %s) "
                "returning id",
                (vector, log["id"]),
            )
            group = await cur.fetchone()
            assert group is not None
            group_id: uuid.UUID = group["id"]
            return group_id

        return add

    @pytest.fixture
    def is_stale(self, db: AsyncConnection[DictRow]) -> IsStale:
        async def stale(group_id: uuid.UUID) -> bool:
            cur = await db.execute(
                "select latest_answer_stale from question_groups where id = %s", (group_id,)
            )
            row = await cur.fetchone()
            assert row is not None
            return bool(row["latest_answer_stale"])

        return stale
