"""Live data seed folders: `live_datasets.yaml` (definitions) and `<name>.csv` per data set.

Shared by `scripts/seed_live_data.py` and the evaluation runner's `--prepare` (#29). Every
row is validated (`read_csv`) before anything is written.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from app.livedata.service import read_csv
from app.repo.live_data import (
    DatasetDef,
    DatasetExistsError,
    FieldDef,
    LiveDataRepo,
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
    read = read_csv(definition, text)
    if read.problems:
        raise ValueError(f"{filename} {read.problems[0]}")
    return [(row.key, row.values) for row in read.rows]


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


async def apply_seed(sets: Sequence[SeedSet], repo: LiveDataRepo) -> list[str]:
    """Create missing data sets and upsert their rows (changed_by "seed"). Rows not in the seed
    are left alone, so it is safe to re-run. Returns one summary line per data set."""
    lines = []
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
        lines.append(f"{status}  {name}: {summary}")
    return lines
