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
import csv
import io
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run as a plain script

from app.config import Settings
from app.livedata.service import RowError, parse_row
from app.repo.db import create_pool
from app.repo.live_data import (
    DatasetDef,
    DatasetExistsError,
    FieldDef,
    LiveDataRepo,
    PgLiveDataRepo,
    Scalar,
)

DEFINITIONS = "live_datasets.yaml"
CHANGED_BY = "seed"


@dataclass(frozen=True)
class SeedSet:
    definition: DatasetDef
    rows: list[tuple[str, dict[str, Scalar]]]


def _definition(data: Mapping[str, Any]) -> DatasetDef:
    return DatasetDef(
        name=data["name"],
        title=data["title"],
        description=data.get("description"),
        key_field=data["key_field"],
        fields=tuple(FieldDef.from_json(f) for f in data["fields"]),
    )


def parse_csv(
    definition: DatasetDef, text: str, filename: str
) -> list[tuple[str, dict[str, Scalar]]]:
    """Validated rows of one CSV. Raises ValueError naming the file, line and problem."""
    rows: list[tuple[str, dict[str, Scalar]]] = []
    seen: set[str] = set()
    reader = csv.DictReader(io.StringIO(text))
    for record in reader:
        line = f"{filename} line {reader.line_num}"
        if None in record:
            raise ValueError(f"{line}: more values than columns")
        try:
            key, values = parse_row(definition, record)
        except RowError as exc:
            raise ValueError(f"{line}: {exc}") from None
        if key in seen:
            raise ValueError(f"{line}: duplicate key {key!r}")
        seen.add(key)
        rows.append((key, values))
    return rows


def load_seed(folder: Path) -> list[SeedSet]:
    """Read and validate the whole seed folder. Raises ValueError."""
    path = folder / DEFINITIONS
    if not path.is_file():
        raise ValueError(f"{path} not found")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a list of data sets")
    sets: list[SeedSet] = []
    for entry in data:
        try:
            definition = _definition(entry)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{path}: bad data set definition: {exc}") from None
        csv_path = folder / f"{definition.name}.csv"
        if not csv_path.is_file():
            raise ValueError(f"{csv_path} not found")
        rows = parse_csv(definition, csv_path.read_text(encoding="utf-8-sig"), csv_path.name)
        sets.append(SeedSet(definition, rows))
    return sets


async def seed(sets: list[SeedSet], repo: LiveDataRepo) -> None:
    for item in sets:
        name = item.definition.name
        try:
            await repo.create_dataset(item.definition)
            status = "created"
        except DatasetExistsError:
            status = "exists "
        counts = {"added": 0, "changed": 0, "unchanged": 0}
        for key, values in item.rows:
            counts[await repo.upsert_fact(name, key, values, CHANGED_BY)] += 1
        summary = ", ".join(f"{n} {k}" for k, n in counts.items())
        print(f"{status}  {name}: {summary}")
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
