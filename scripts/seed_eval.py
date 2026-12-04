"""Check the evaluation seed files and upsert the cases into eval_cases (FR-19).

Usage:
    python scripts/seed_eval.py data/seed --check   # validate only, no database
    python scripts/seed_eval.py data/seed           # DATABASE_URL
    python scripts/seed_eval.py data/seed --test    # TEST_DATABASE_URL

Reads `eval_cases.yaml`, `verified_answers.yaml` and the live data seed (`live_datasets.yaml`
plus CSVs) from the folder, and checks them together before writing anything:

- every case is well formed, ids are unique, and each category has its v1 minimum;
- every live check points at a value in the seed live data;
- every verified answer template would pass approval (no literal live values, placeholders
  resolve).

Cases are upserted by `id` (`eval_cases.slug`, origin `manual`). Manual cases no longer in the
file are kept, with their run history, but made inactive. Cases created by approving a
verified answer are never touched. Verified answers themselves are loaded by the evaluation
runner's `--prepare` step (#29), which embeds them; this script only checks them.
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run as a plain script

from app.business import BusinessConfigError, load_business_config
from app.config import Settings
from app.livedata.seed import load_seed
from app.repo.db import create_pool
from app.repo.eval_cases import EvalCaseDef, EvalCasesRepo, PgEvalCasesRepo
from app.reports.eval_cases import (
    CASES_FILE,
    VERIFIED_FILE,
    EvalFileError,
    VerifiedSeed,
    load_eval_seed,
)


def load(folder: Path, settings: Settings) -> tuple[list[EvalCaseDef], list[VerifiedSeed]]:
    """Read and check the seed folder. Raises ValueError listing every problem found."""
    sets = load_seed(folder)
    try:
        entities = load_business_config(settings.business_config_path).entities
        return load_eval_seed(folder, sets, entities)
    except (BusinessConfigError, EvalFileError) as exc:
        raise ValueError(str(exc)) from None


async def seed(cases: list[EvalCaseDef], repo: EvalCasesRepo) -> None:
    counts = await repo.seed_manual(cases)
    print(
        f"eval_cases: {counts.added} added, {counts.changed} changed, "
        f"{counts.unchanged} unchanged, {counts.retired} retired"
    )


async def run(
    argv: list[str] | None = None,
    settings: Settings | None = None,
    *,
    repo: EvalCasesRepo | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "folder", type=Path, help=f"folder with {CASES_FILE}, {VERIFIED_FILE} and live data"
    )
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--test", action="store_true", help="use TEST_DATABASE_URL")
    target.add_argument("--check", action="store_true", help="validate only")
    args = parser.parse_args(argv)

    settings = settings or Settings()
    try:
        cases, answers = load(args.folder, settings)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    print(f"OK: {len(cases)} cases, {len(answers)} verified answers.")
    if args.check:
        return 0

    if repo is not None:  # tests
        await seed(cases, repo)
        return 0

    name = "TEST_DATABASE_URL" if args.test else "DATABASE_URL"
    url = settings.test_database_url if args.test else settings.database_url
    if url is None:
        print(f"{name} is not set.", file=sys.stderr)
        return 2
    pool = create_pool(url.get_secret_value(), max_size=1)
    await pool.open()
    try:
        await seed(cases, PgEvalCasesRepo(pool))
    finally:
        await pool.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
