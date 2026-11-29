"""SettingsRepo contract, run against both FakeSettingsRepo and PgSettingsRepo.

The same tests on both keep the fake honest: anything the fake allows, Postgres allows.
"""

from collections.abc import AsyncIterator

import pytest
from psycopg import AsyncConnection
from psycopg.rows import DictRow

from app.repo.db import create_pool
from app.repo.settings import PgSettingsRepo, SettingsRepo
from tests.fakes import FakeSettingsRepo


class SettingsRepoContract:
    """Subclasses provide a `repo` fixture."""

    async def test_missing_key_is_none(self, repo: SettingsRepo) -> None:
        assert await repo.get("bot_enabled") is None

    async def test_set_then_get(self, repo: SettingsRepo) -> None:
        await repo.set("bot_enabled", False)
        assert await repo.get("bot_enabled") is False

    async def test_set_replaces(self, repo: SettingsRepo) -> None:
        await repo.set("bot_enabled", True)
        await repo.set("bot_enabled", False)
        assert await repo.get("bot_enabled") is False

    async def test_json_round_trip(self, repo: SettingsRepo) -> None:
        value = {"starter": ["How long is ABC?"], "limit": 30, "ratio": 0.5, "note": None}
        await repo.set("ui", value)
        assert await repo.get("ui") == value

    async def test_stored_value_is_a_copy(self, repo: SettingsRepo) -> None:
        value: dict[str, list[str]] = {"items": ["a"]}
        await repo.set("x", value)  # type: ignore[arg-type]
        value["items"].append("b")
        assert await repo.get("x") == {"items": ["a"]}


class TestFakeSettingsRepo(SettingsRepoContract):
    @pytest.fixture
    def repo(self) -> SettingsRepo:
        return FakeSettingsRepo()


class TestPgSettingsRepo(SettingsRepoContract):
    @pytest.fixture
    async def repo(
        self, database_url: str, schema: str, db: AsyncConnection[DictRow]
    ) -> AsyncIterator[SettingsRepo]:
        pool = create_pool(database_url, schema=schema)
        await pool.open()
        try:
            yield PgSettingsRepo(pool)
        finally:
            await pool.close()
