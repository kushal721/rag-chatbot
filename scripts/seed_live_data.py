"""Create the live data sets and their rows from a seed folder (docs/live-data.md).

Usage:
    python scripts/seed_live_data.py data/seed          # DATABASE_URL
    python scripts/seed_live_data.py data/seed --test   # TEST_DATABASE_URL

Reads `live_datasets.yaml` (definitions) and `<name>.csv` per data set. Every row is
validated before anything is written. Missing data sets are created; existing ones keep their
definition. Rows are added or updated (with history, changed_by "seed"); rows that aren't in
the CSV are left alone, so running it again is safe.
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run as a plain script

from app.config import Settings
from app.livedata.seed import DEFINITIONS, SeedSet, apply_seed, load_seed, parse_csv
from app.repo.db import create_pool
from app.repo.live_data import LiveDataRepo, PgLiveDataRepo

__all__ = ["SeedSet", "load_seed", "parse_csv", "run", "seed"]


async def seed(sets: list[SeedSet], repo: LiveDataRepo) -> None:
    for line in await apply_seed(sets, repo):
        print(line)
    print(f"Done: {len(sets)} data set(s).")


async def run(
    argv: list[str] | None = None,
    settings: Settings | None = None,
    *,
    repo: LiveDataRepo | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path, help=f"folder with {DEFINITIONS} and CSV files")
    parser.add_argument("--test", action="store_true", help="use TEST_DATABASE_URL")
    args = parser.parse_args(argv)

    try:
        sets = load_seed(args.folder)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    if repo is not None:  # tests
        await seed(sets, repo)
        return 0

    settings = settings or Settings()
    name = "TEST_DATABASE_URL" if args.test else "DATABASE_URL"
    url = settings.test_database_url if args.test else settings.database_url
    if url is None:
        print(f"{name} is not set.", file=sys.stderr)
        return 2
    pool = create_pool(url.get_secret_value(), max_size=1)
    await pool.open()
    try:
        await seed(sets, PgLiveDataRepo(pool))
    finally:
        await pool.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
