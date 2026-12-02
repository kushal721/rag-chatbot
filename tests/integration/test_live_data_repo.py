"""LiveDataRepo contract on the fake and on Postgres (same tests for both)."""

from collections.abc import AsyncIterator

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
    UnknownDatasetError,
)
from tests.fakes import FakeLiveDataRepo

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
    """Subclasses provide a `repo` fixture."""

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


class TestFakeLiveDataRepo(LiveDataContract):
    @pytest.fixture
    def repo(self) -> LiveDataRepo:
        return FakeLiveDataRepo()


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
