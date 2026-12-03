"""live_datasets, live_facts and live_fact_history (docs/live-data.md, FR-7).

A data set has typed fields; each row (fact) is a key plus a JSON object of field values.
Every row change is one transaction that writes the row, a history entry (old and new values,
who), bumps the data set's `updated_at` and marks the question groups whose latest answer used
a changed value `latest_answer_stale` (FR-17, docs/live-data.md section 5). Writing the same
values again changes nothing and writes no history. Values are validated before they get here
(`app/livedata/service.py`).
"""

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol, get_args

from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

FieldType = Literal["text", "number", "int", "date", "money"]
FIELD_TYPES: tuple[str, ...] = get_args(FieldType)
Source = Literal["manual", "sheet"]
FactChange = Literal["added", "changed", "unchanged"]
# Stored values: text, numbers (money and number as int when whole), dates as ISO strings.
type Scalar = str | int | float

# Data set and field names appear in placeholders ({dataset.field:key}) and tool calls.
NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass(frozen=True)
class FieldDef:
    name: str
    type: FieldType
    required: bool = False
    unit: str | None = None  # e.g. "USD", "NPR", "days", "%"

    def to_json(self) -> dict[str, Any]:
        return {"name": self.name, "type": self.type, "required": self.required, "unit": self.unit}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> "FieldDef":
        return cls(
            name=data["name"],
            type=data["type"],
            required=bool(data.get("required", False)),
            unit=data.get("unit"),
        )


@dataclass(frozen=True)
class DatasetDef:
    """A data set's definition. Raises ValueError when it is not usable."""

    name: str
    title: str
    key_field: str
    fields: tuple[FieldDef, ...]
    description: str | None = None

    def __post_init__(self) -> None:
        if not NAME_PATTERN.fullmatch(self.name):
            raise ValueError(f"data set name {self.name!r} must match {NAME_PATTERN.pattern}")
        if not self.title.strip():
            raise ValueError(f"data set {self.name}: title is empty")
        if not self.fields:
            raise ValueError(f"data set {self.name}: no fields")
        names = [f.name for f in self.fields]
        if len(set(names)) != len(names):
            raise ValueError(f"data set {self.name}: duplicate field names")
        if self.key_field in names:
            raise ValueError(f"data set {self.name}: key_field {self.key_field!r} is also a field")
        for f in self.fields:
            if not NAME_PATTERN.fullmatch(f.name):
                raise ValueError(f"data set {self.name}: field name {f.name!r} is not valid")
            if f.type not in FIELD_TYPES:
                raise ValueError(f"data set {self.name}: field {f.name}: unknown type {f.type!r}")

    def field(self, name: str) -> FieldDef | None:
        return next((f for f in self.fields if f.name == name), None)


@dataclass(frozen=True)
class SheetLink:
    sheet_id: str  # spreadsheet ID, or a "Publish to web" CSV link
    sheet_range: str  # e.g. "Prices!A1:E50"; the first row holds the column names
    column_map: Mapping[str, str]  # sheet column name -> data set column


@dataclass(frozen=True)
class LiveDataset:
    id: uuid.UUID
    definition: DatasetDef
    source: Source
    updated_at: datetime  # last row change (or creation)
    last_synced_at: datetime | None = None  # last sync that read the sheet (ok or partial)
    last_sync_status: str | None = None
    sheet: SheetLink | None = None  # set while source = 'sheet'

    @property
    def name(self) -> str:
        return self.definition.name


@dataclass(frozen=True)
class LiveFact:
    key: str
    values: Mapping[str, Scalar]  # blank optional fields are left out
    updated_at: datetime
    updated_by: str | None


@dataclass(frozen=True)
class HistoryEntry:
    key: str
    old_values: Mapping[str, Scalar] | None  # None: row added
    new_values: Mapping[str, Scalar] | None  # None: row deleted
    changed_by: str | None
    changed_at: datetime


def changed_fact_ids(
    dataset: str,
    key: str,
    old: Mapping[str, Scalar] | None,
    new: Mapping[str, Scalar] | None,
) -> list[str]:
    """The `dataset:key:field` ids (as in question_log.live_facts_used) whose value differs
    between `old` and `new`; None is a missing row."""
    before, after = old or {}, new or {}
    fields = sorted(f for f in {*before, *after} if before.get(f) != after.get(f))
    return [f"{dataset}:{key}:{f}" for f in fields]


@dataclass(frozen=True)
class SyncRun:
    id: int
    started_at: datetime
    finished_at: datetime | None
    status: str | None  # ok | partial | failed; None while running
    added: int | None
    changed: int | None
    removed: int | None
    errors: list[dict[str, Any]]  # {row, column, message}


class DatasetExistsError(Exception):
    pass


class UnknownDatasetError(Exception):
    pass


class LiveDataRepo(Protocol):
    async def list_datasets(self) -> list[LiveDataset]:
        """All data sets, by name."""
        ...

    async def get_dataset(self, name: str) -> LiveDataset | None: ...

    async def create_dataset(self, definition: DatasetDef) -> LiveDataset:
        """Create a manual data set. Raises DatasetExistsError if the name is taken."""
        ...

    async def list_facts(self, dataset: str) -> list[LiveFact]:
        """All rows of a data set, by key. Raises UnknownDatasetError."""
        ...

    async def upsert_fact(
        self, dataset: str, key: str, values: Mapping[str, Scalar], changed_by: str
    ) -> FactChange:
        """Add or replace a row, with history. Raises UnknownDatasetError."""
        ...

    async def delete_fact(self, dataset: str, key: str, changed_by: str) -> bool:
        """Delete a row, with history. False if there was no such row."""
        ...

    async def history(self, dataset: str, *, limit: int = 100) -> list[HistoryEntry]:
        """Changes to a data set, newest first. Raises UnknownDatasetError."""
        ...

    async def count_rows(self) -> dict[str, int]:
        """Rows per data set name (every data set, 0 when empty)."""
        ...

    async def link_sheet(self, dataset: str, link: SheetLink) -> LiveDataset:
        """Source becomes `sheet` (rows read-only in admin). Raises UnknownDatasetError."""
        ...

    async def unlink_sheet(self, dataset: str) -> LiveDataset:
        """Source back to `manual`; rows stay and become editable. Raises UnknownDatasetError."""
        ...

    async def start_sync(self, dataset: str) -> int:
        """A `sheet_sync_log` row for a run that is starting; its id."""
        ...

    async def finish_sync(
        self,
        run_id: int,
        status: str,
        added: int,
        changed: int,
        removed: int,
        errors: list[dict[str, Any]],
    ) -> None:
        """Close the run and set the data set's `last_sync_status`; `last_synced_at` moves only
        when the sheet was read (`ok`, `partial`), so a failure doesn't hide stale data."""
        ...

    async def sync_runs(self, dataset: str, *, limit: int = 20) -> list[SyncRun]:
        """Sync runs, newest first. Raises UnknownDatasetError."""
        ...


def _dataset(row: Mapping[str, Any]) -> LiveDataset:
    return LiveDataset(
        id=row["id"],
        definition=DatasetDef(
            name=row["name"],
            title=row["title"],
            description=row["description"],
            key_field=row["key_field"],
            fields=tuple(FieldDef.from_json(f) for f in row["fields"]),
        ),
        source=row["source"],
        updated_at=row["updated_at"],
        last_synced_at=row["last_synced_at"],
        last_sync_status=row["last_sync_status"],
        sheet=(
            SheetLink(row["sheet_id"], row["sheet_range"], dict(row["column_map"] or {}))
            if row["source"] == "sheet" and row["sheet_id"]
            else None
        ),
    )


def _fact(row: Mapping[str, Any]) -> LiveFact:
    return LiveFact(
        key=row["key"],
        values=row["values"],
        updated_at=row["updated_at"],
        updated_by=row["updated_by"],
    )


class PgLiveDataRepo:
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> None:
        self._pool = pool

    async def list_datasets(self) -> list[LiveDataset]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, name, title, description, key_field, fields, source, updated_at,
                  last_synced_at, last_sync_status, sheet_id, sheet_range, column_map
                from live_datasets order by name
                """
            )
            rows = await cur.fetchall()
        return [_dataset(r) for r in rows]

    async def get_dataset(self, name: str) -> LiveDataset | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, name, title, description, key_field, fields, source, updated_at,
                  last_synced_at, last_sync_status, sheet_id, sheet_range, column_map
                from live_datasets where name = %s
                """,
                (name,),
            )
            row = await cur.fetchone()
        return None if row is None else _dataset(row)

    async def create_dataset(self, definition: DatasetDef) -> LiveDataset:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                insert into live_datasets (name, title, description, key_field, fields)
                values (%s, %s, %s, %s, %s)
                on conflict (name) do nothing
                returning id, name, title, description, key_field, fields, source, updated_at,
                  last_synced_at, last_sync_status, sheet_id, sheet_range, column_map
                """,
                (
                    definition.name,
                    definition.title,
                    definition.description,
                    definition.key_field,
                    Jsonb([f.to_json() for f in definition.fields]),
                ),
            )
            row = await cur.fetchone()
        if row is None:
            raise DatasetExistsError(definition.name)
        return _dataset(row)

    async def list_facts(self, dataset: str) -> list[LiveFact]:
        async with self._pool.connection() as conn:
            dataset_id = await self._dataset_id(conn, dataset)
            cur = await conn.execute(
                """
                select key, "values", updated_at, updated_by
                from live_facts where dataset_id = %s order by key
                """,
                (dataset_id,),
            )
            rows = await cur.fetchall()
        return [_fact(r) for r in rows]

    async def upsert_fact(
        self, dataset: str, key: str, values: Mapping[str, Scalar], changed_by: str
    ) -> FactChange:
        new = dict(values)
        async with self._pool.connection() as conn, conn.transaction():
            # Locking the data set row serialises writes to it; released at commit.
            dataset_id = await self._dataset_id(conn, dataset, lock=True)
            cur = await conn.execute(
                'select "values" from live_facts where dataset_id = %s and key = %s',
                (dataset_id, key),
            )
            row = await cur.fetchone()
            old = None if row is None else row["values"]
            if old == new:
                return "unchanged"
            await conn.execute(
                """
                insert into live_facts (dataset_id, key, "values", updated_by)
                values (%s, %s, %s, %s)
                on conflict (dataset_id, key) do update
                  set "values" = excluded."values", updated_at = now(),
                    updated_by = excluded.updated_by
                """,
                (dataset_id, key, Jsonb(new), changed_by),
            )
            await self._record_change(conn, dataset_id, dataset, key, old, new, changed_by)
        return "added" if old is None else "changed"

    async def delete_fact(self, dataset: str, key: str, changed_by: str) -> bool:
        async with self._pool.connection() as conn, conn.transaction():
            dataset_id = await self._dataset_id(conn, dataset, lock=True)
            cur = await conn.execute(
                """
                delete from live_facts where dataset_id = %s and key = %s
                returning "values"
                """,
                (dataset_id, key),
            )
            row = await cur.fetchone()
            if row is None:
                return False
            await self._record_change(
                conn, dataset_id, dataset, key, row["values"], None, changed_by
            )
        return True

    async def history(self, dataset: str, *, limit: int = 100) -> list[HistoryEntry]:
        async with self._pool.connection() as conn:
            dataset_id = await self._dataset_id(conn, dataset)
            cur = await conn.execute(
                """
                select key, old_values, new_values, changed_by, changed_at
                from live_fact_history where dataset_id = %s
                order by changed_at desc, id desc limit %s
                """,
                (dataset_id, limit),
            )
            rows = await cur.fetchall()
        return [HistoryEntry(**r) for r in rows]

    async def count_rows(self) -> dict[str, int]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select d.name, count(f.id) as n
                from live_datasets d left join live_facts f on f.dataset_id = d.id
                group by d.name
                """
            )
            rows = await cur.fetchall()
        return {r["name"]: int(r["n"]) for r in rows}

    async def link_sheet(self, dataset: str, link: SheetLink) -> LiveDataset:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                update live_datasets
                set source = 'sheet', sheet_id = %s, sheet_range = %s, column_map = %s
                where name = %s
                returning id, name, title, description, key_field, fields, source, updated_at,
                  last_synced_at, last_sync_status, sheet_id, sheet_range, column_map
                """,
                (link.sheet_id, link.sheet_range, Jsonb(dict(link.column_map)), dataset),
            )
            row = await cur.fetchone()
        if row is None:
            raise UnknownDatasetError(dataset)
        return _dataset(row)

    async def unlink_sheet(self, dataset: str) -> LiveDataset:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                update live_datasets
                set source = 'manual', sheet_id = null, sheet_range = null, column_map = null
                where name = %s
                returning id, name, title, description, key_field, fields, source, updated_at,
                  last_synced_at, last_sync_status, sheet_id, sheet_range, column_map
                """,
                (dataset,),
            )
            row = await cur.fetchone()
        if row is None:
            raise UnknownDatasetError(dataset)
        return _dataset(row)

    async def start_sync(self, dataset: str) -> int:
        async with self._pool.connection() as conn:
            dataset_id = await self._dataset_id(conn, dataset)
            cur = await conn.execute(
                "insert into sheet_sync_log (dataset_id) values (%s) returning id", (dataset_id,)
            )
            row = await cur.fetchone()
        if row is None:  # pragma: no cover - insert ... returning always returns a row
            raise RuntimeError("sheet_sync_log insert returned no row")
        run_id: int = row["id"]
        return run_id

    async def finish_sync(
        self,
        run_id: int,
        status: str,
        added: int,
        changed: int,
        removed: int,
        errors: list[dict[str, Any]],
    ) -> None:
        async with self._pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """
                update sheet_sync_log
                set finished_at = now(), status = %s, added = %s, changed = %s, removed = %s,
                  errors = %s
                where id = %s
                returning dataset_id
                """,
                (status, added, changed, removed, Jsonb(errors), run_id),
            )
            row = await cur.fetchone()
            if row is None:
                return
            await conn.execute(
                """
                update live_datasets
                set last_sync_status = %s,
                  last_synced_at = case when %s = 'failed' then last_synced_at else now() end
                where id = %s
                """,
                (status, status, row["dataset_id"]),
            )

    async def sync_runs(self, dataset: str, *, limit: int = 20) -> list[SyncRun]:
        async with self._pool.connection() as conn:
            dataset_id = await self._dataset_id(conn, dataset)
            cur = await conn.execute(
                """
                select id, started_at, finished_at, status, added, changed, removed,
                  coalesce(errors, '[]'::jsonb) as errors
                from sheet_sync_log where dataset_id = %s
                order by started_at desc, id desc limit %s
                """,
                (dataset_id, limit),
            )
            rows = await cur.fetchall()
        return [SyncRun(**r) for r in rows]

    @staticmethod
    async def _dataset_id(
        conn: AsyncConnection[DictRow], name: str, *, lock: bool = False
    ) -> uuid.UUID:
        query = (
            "select id from live_datasets where name = %s for update"
            if lock
            else "select id from live_datasets where name = %s"
        )
        cur = await conn.execute(query, (name,))
        row = await cur.fetchone()
        if row is None:
            raise UnknownDatasetError(name)
        dataset_id: uuid.UUID = row["id"]
        return dataset_id

    @staticmethod
    async def _record_change(
        conn: AsyncConnection[DictRow],
        dataset_id: uuid.UUID,
        dataset: str,
        key: str,
        old: Mapping[str, Scalar] | None,
        new: Mapping[str, Scalar] | None,
        changed_by: str,
    ) -> None:
        await conn.execute(
            """
            insert into live_fact_history (dataset_id, key, old_values, new_values, changed_by)
            values (%s, %s, %s, %s, %s)
            """,
            (
                dataset_id,
                key,
                None if old is None else Jsonb(dict(old)),
                None if new is None else Jsonb(dict(new)),
                changed_by,
            ),
        )
        await conn.execute(
            "update live_datasets set updated_at = now() where id = %s", (dataset_id,)
        )
        # FR-17: a group's latest answer that used a changed value is out of date.
        await conn.execute(
            """
            update question_groups g set latest_answer_stale = true
            from question_log l
            where l.id = g.latest_log_id and not g.latest_answer_stale
              and l.live_facts_used && %s::text[]
            """,
            (changed_fact_ids(dataset, key, old, new),),
        )
