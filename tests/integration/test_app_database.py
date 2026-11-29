"""The app opens the connection pool at startup when DATABASE_URL is set."""

from fastapi.testclient import TestClient
from psycopg import AsyncConnection
from psycopg.rows import DictRow

from app.config import Settings
from app.main import create_app
from app.repo import Repos


def test_app_without_database_has_no_pool() -> None:
    app = create_app(Settings(_env_file=None))  # type: ignore[call-arg]
    with TestClient(app):
        assert app.state.pool is None
        assert app.state.repos is None


async def test_app_opens_and_closes_pool(database_url: str, db: AsyncConnection[DictRow]) -> None:
    app = create_app(Settings(_env_file=None, database_url=database_url))  # type: ignore[call-arg]
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        pool = app.state.pool
        assert pool is not None and not pool.closed
        assert isinstance(app.state.repos, Repos)
    assert pool.closed
