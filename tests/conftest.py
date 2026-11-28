"""Shared test setup.

Runs before any test module is imported. `app.main` builds the app at import time, so the
settings must already be isolated from the developer's shell and `.env` at that point.
Otherwise e.g. `APP_ENV=production` in a local `.env` would break test collection.
"""

import os

from app.config import Settings

for _name in Settings.model_fields:
    os.environ.pop(_name.upper(), None)
os.environ["APP_ENV"] = "test"
Settings.model_config["env_file"] = None  # never read a local .env in tests
