"""scripts/migrate.py command-line behaviour without a database."""

import pytest

from app.config import Settings
from scripts.migrate import run


async def test_missing_database_url(capsys: pytest.CaptureFixture[str]) -> None:
    assert await run([], Settings(_env_file=None)) == 2  # type: ignore[call-arg]
    assert "DATABASE_URL is not set" in capsys.readouterr().err


async def test_missing_test_database_url(capsys: pytest.CaptureFixture[str]) -> None:
    assert await run(["--test"], Settings(_env_file=None)) == 2  # type: ignore[call-arg]
    assert "TEST_DATABASE_URL is not set" in capsys.readouterr().err
