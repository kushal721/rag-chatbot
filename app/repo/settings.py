"""App settings stored in the `settings` table (e.g. `bot_enabled`), as JSON values."""

from typing import Protocol

from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

type Json = dict[str, Json] | list[Json] | str | int | float | bool | None

# Off: POST /chat gives the fallback with contact details and calls no provider (Admin →
# Settings). Unset counts as on.
BOT_ENABLED = "bot_enabled"


async def bot_enabled(repo: "SettingsRepo") -> bool:
    return await repo.get(BOT_ENABLED) is not False


class SettingsRepo(Protocol):
    async def get(self, key: str) -> Json:
        """The stored value, or None if the key isn't set."""
        ...

    async def set(self, key: str, value: Json) -> None:
        """Insert or replace the value for `key`."""
        ...


class PgSettingsRepo:
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> None:
        self._pool = pool

    async def get(self, key: str) -> Json:
        async with self._pool.connection() as conn:
            cur = await conn.execute("select value from settings where key = %s", (key,))
            row = await cur.fetchone()
        if row is None:
            return None
        value: Json = row["value"]
        return value

    async def set(self, key: str, value: Json) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                """
                insert into settings (key, value) values (%s, %s)
                on conflict (key) do update set value = excluded.value
                """,
                (key, Jsonb(value)),
            )
