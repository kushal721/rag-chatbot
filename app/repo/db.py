"""Postgres connections: a single connection for scripts and an async pool for the app.

Supabase's pooler on port 6543 runs in transaction mode, which breaks server-side prepared
statements, so they are disabled (`prepare_threshold=None`) everywhere.
"""

import re
from typing import Any

from pgvector.psycopg import register_vector_async
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

_SCHEMA = re.compile(r"^[a-z_][a-z0-9_]*$")


def _connection_kwargs(schema: str | None) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"prepare_threshold": None, "row_factory": dict_row}
    if schema is not None:
        # Used by tests to isolate each run in its own schema.
        if not _SCHEMA.match(schema):
            raise ValueError(f"invalid schema name: {schema!r}")
        kwargs["options"] = f"-c search_path={schema},public"
    return kwargs


async def connect(url: str, *, schema: str | None = None) -> AsyncConnection[DictRow]:
    """One connection (scripts, migrations). Caller closes it (`async with`)."""
    return await AsyncConnection.connect(url, **_connection_kwargs(schema))


async def _configure(conn: AsyncConnection[DictRow]) -> None:
    # Needs the vector extension, so run migrations before starting the app.
    await register_vector_async(conn)


def create_pool(
    url: str, *, schema: str | None = None, min_size: int = 1, max_size: int = 5
) -> AsyncConnectionPool[AsyncConnection[DictRow]]:
    """Connection pool for the app; call `await pool.open()` at startup, `close()` at shutdown.

    `pool.connection()` commits when the block succeeds and rolls back on error.
    """
    return AsyncConnectionPool(
        url,
        connection_class=AsyncConnection[DictRow],
        kwargs=_connection_kwargs(schema),
        configure=_configure,
        min_size=min_size,
        max_size=max_size,
        open=False,
    )
