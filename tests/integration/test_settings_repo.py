"""SettingsRepo contract, run against both FakeSettingsRepo and PgSettingsRepo.

The same tests on both keep the fake honest: anything the fake allows, Postgres allows.
"""

from collections.abc import AsyncIterator

import pytest

from app.repo.db import create_pool
from app.repo.settings import PgSettingsRepo, SettingsRepo
from tests.fakes import FakeSettingsRepo


@pytest.fixture(params=["fake", "postgres"])
async def repo(request: pytest.FixtureRequest) -> AsyncIterator[SettingsRepo]:
    if request.param == "fake":
        yield FakeSettingsRepo()
        return
    database_url: str = request.getfixturevalue("database_url")
    request.getfixturevalue("db")  # migrated schema
    schema: str = request.getfixturevalue("schema")
    pool = create_pool(database_url, schema=schema)
    await pool.open()
    try:
        yield PgSettingsRepo(pool)
    finally:
        await pool.close()


async def test_missing_key_is_none(repo: SettingsRepo) -> None:
    assert await repo.get("bot_enabled") is None


async def test_set_then_get(repo: SettingsRepo) -> None:
    await repo.set("bot_enabled", False)
    assert await repo.get("bot_enabled") is False


async def test_set_replaces(repo: SettingsRepo) -> None:
    await repo.set("bot_enabled", True)
    await repo.set("bot_enabled", False)
    assert await repo.get("bot_enabled") is False


async def test_json_round_trip(repo: SettingsRepo) -> None:
    value = {"starter": ["How long is ABC?"], "limit": 30, "ratio": 0.5, "note": None}
    await repo.set("ui", value)
    assert await repo.get("ui") == value


async def test_stored_value_is_a_copy(repo: SettingsRepo) -> None:
    value: dict[str, list[str]] = {"items": ["a"]}
    await repo.set("x", value)  # type: ignore[arg-type]
    value["items"].append("b")
    assert await repo.get("x") == {"items": ["a"]}
