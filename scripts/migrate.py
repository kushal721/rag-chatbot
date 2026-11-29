"""Apply database migrations from db/migrations/.

Usage:
    python scripts/migrate.py          # DATABASE_URL
    python scripts/migrate.py --test   # TEST_DATABASE_URL
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run as a plain script

from app.config import Settings
from app.repo.db import connect
from app.repo.migrations import MigrationError, apply, discover


async def run(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--test", action="store_true", help="use TEST_DATABASE_URL")
    args = parser.parse_args(argv)
    settings = settings or Settings()
    name = "TEST_DATABASE_URL" if args.test else "DATABASE_URL"
    url = settings.test_database_url if args.test else settings.database_url
    if url is None:
        print(f"{name} is not set.", file=sys.stderr)
        return 2
    try:
        migrations = discover()
        async with await connect(url.get_secret_value()) as conn:
            applied = await apply(conn, migrations)
    except MigrationError as exc:
        print(f"Migration error: {exc}", file=sys.stderr)
        return 1
    if applied:
        print(f"Applied {len(applied)} migration(s): {', '.join(applied)}")
    else:
        print(f"Up to date ({len(migrations)} migration(s)).")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
