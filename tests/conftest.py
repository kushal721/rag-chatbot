"""Shared test setup.

Runs before any test module is imported. `app.main` builds the app at import time, so the
settings must already be isolated from the developer's shell and `.env` at that point.
Otherwise e.g. `APP_ENV=production` in a local `.env` would break test collection.
"""

import os

import pytest

from app.config import Settings

# Captured before the environment is cleared below; only database tests use it.
_TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL") or None

for _name in Settings.model_fields:
    os.environ.pop(_name.upper(), None)
os.environ["APP_ENV"] = "test"
Settings.model_config["env_file"] = None  # never read a local .env in tests


@pytest.fixture(scope="session")
def database_url() -> str:
    """Postgres + pgvector for database tests. CI provides one; locally these tests skip."""
    if _TEST_DATABASE_URL is None:
        pytest.skip("TEST_DATABASE_URL not set (database tests run in CI)")
    return _TEST_DATABASE_URL
