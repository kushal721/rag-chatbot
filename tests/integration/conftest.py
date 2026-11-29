"""Database fixtures: every test gets a fresh, throwaway schema on TEST_DATABASE_URL."""

import uuid
from collections.abc import AsyncIterator

import pytest
from psycopg import AsyncConnection, sql
from psycopg.rows import DictRow

from app.repo.db import connect
from app.repo.migrations import apply, discover


@pytest.fixture
async def schema(database_url: str) -> AsyncIterator[str]:
    name = f"t_{uuid.uuid4().hex[:12]}"
    async with await connect(database_url) as conn:
        # In public, so it outlives the per-test schemas (migration's create is then a no-op).
        await conn.execute("create extension if not exists vector schema public")
        await conn.execute(sql.SQL("create schema {}").format(sql.Identifier(name)))
        await conn.commit()
    yield name
    async with await connect(database_url) as conn:
        await conn.execute(sql.SQL("drop schema {} cascade").format(sql.Identifier(name)))
        await conn.commit()


@pytest.fixture
async def db(database_url: str, schema: str) -> AsyncIterator[AsyncConnection[DictRow]]:
    """Autocommit connection to a freshly migrated schema."""
    async with await connect(database_url, schema=schema) as conn:
        await apply(conn, discover())
        await conn.set_autocommit(True)
        yield conn
