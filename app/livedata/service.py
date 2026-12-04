"""Validate and write live_facts rows, and work out staleness (docs/live-data.md).

The parsing rules are shared by every way rows arrive: the seed script, the admin page and
CSV import (#25) and the Google Sheet sync (#26).

| Type | Accepts | Stored as |
|---|---|---|
| `text` | anything (trimmed) | string |
| `int` | `14`, `1,200` | int |
| `number` | `10`, `12.5`, `1,200.5` | int when whole, else float |
| `money` | `950`, `$950`, `USD 950`, `Rs 3,000`, `950.50 NPR` | int when whole, else float |
| `date` | `2027-03-06`, `06/03/2027` (DD/MM/YYYY) | ISO date string |

Blank optional fields are left out of the stored values; blank required fields are an error.

CSV import and export (FR-15) use the same columns: the key field, then the data set's fields.
"""

import csv
import io
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from app.repo.live_data import (
    DatasetDef,
    FactChange,
    FieldDef,
    LiveDataRepo,
    LiveDataset,
    LiveFact,
    Scalar,
    UnknownDatasetError,
)

# Row keys appear in placeholders ({dataset.field:key}) and tool calls.
KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_NUMBER = r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?|[0-9]+(?:\.[0-9]+)?"
_PLAIN_NUMBER = re.compile(rf"^(?:{_NUMBER})$")
# An optional currency symbol or code before or after the amount ("$950", "Rs. 3,000", "950 USD").
_CURRENCY = r"[$€£₹]|(?:USD|NPR|INR|EUR|GBP|NRs|Rs)\.?"
_MONEY = re.compile(
    rf"^(?:{_CURRENCY})?\s*(?P<amount>{_NUMBER})\s*(?:USD|NPR|INR|EUR|GBP)?$", re.IGNORECASE
)
_DMY = re.compile(r"^(?P<d>[0-9]{1,2})/(?P<m>[0-9]{1,2})/(?P<y>[0-9]{4})$")


class RowError(ValueError):
    def __init__(self, column: str, message: str) -> None:
        super().__init__(f"{column}: {message}")
        self.column = column
        self.message = message


def _number(text: str) -> Decimal | None:
    if not _PLAIN_NUMBER.fullmatch(text):
        return None
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation:  # pragma: no cover - the pattern only lets digits through
        return None


def _compact(value: Decimal) -> int | float:
    return int(value) if value == value.to_integral_value() else float(value)


def parse_value(field: FieldDef, raw: str) -> Scalar | None:
    """The typed value of `raw`, or None when blank. Raises RowError when it isn't valid."""
    text = raw.strip()
    if not text:
        return None
    match field.type:
        case "text":
            return text
        case "int":
            number = _number(text)
            if number is None or number != number.to_integral_value():
                raise RowError(field.name, f"{text!r} is not a whole number")
            return int(number)
        case "number":
            number = _number(text)
            if number is None:
                raise RowError(field.name, f"{text!r} is not a number")
            return _compact(number)
        case "money":
            match = _MONEY.fullmatch(text)
            number = None if match is None else _number(match["amount"])
            if number is None:
                raise RowError(field.name, f"{text!r} is not an amount of money")
            return _compact(number.quantize(Decimal("0.01"), ROUND_HALF_UP))
        case "date":
            return _parse_date(field.name, text).isoformat()


def _parse_date(column: str, text: str) -> date:
    try:
        if dmy := _DMY.fullmatch(text):
            return date(int(dmy["y"]), int(dmy["m"]), int(dmy["d"]))
        if len(text) == 10:
            return date.fromisoformat(text)
    except ValueError:
        pass
    raise RowError(column, f"{text!r} is not a date (use YYYY-MM-DD or DD/MM/YYYY)")


def parse_row(
    definition: DatasetDef, raw: Mapping[str, str | None]
) -> tuple[str, dict[str, Scalar]]:
    """Validate one row given as text by column name. Returns (key, values)."""
    known = {definition.key_field, *(f.name for f in definition.fields)}
    for column in raw:
        if column not in known:
            raise RowError(column, "unknown column")
    key = (raw.get(definition.key_field) or "").strip()
    if not key:
        raise RowError(definition.key_field, "missing")
    if not KEY_PATTERN.fullmatch(key):
        raise RowError(
            definition.key_field,
            f"{key!r} must be lowercase letters, digits, '_' or '-' (e.g. abc, abc-2027-03-06)",
        )
    values: dict[str, Scalar] = {}
    for field in definition.fields:
        value = parse_value(field, raw.get(field.name) or "")
        if value is None:
            if field.required:
                raise RowError(field.name, "missing")
            continue
        values[field.name] = value
    return key, values


@dataclass(frozen=True)
class RowWrite:
    key: str
    change: FactChange


async def put_row(
    repo: LiveDataRepo, definition: DatasetDef, raw: Mapping[str, str | None], changed_by: str
) -> RowWrite:
    """Validate a row and add or replace it. Raises RowError before writing anything."""
    key, values = parse_row(definition, raw)
    return RowWrite(key, await repo.upsert_fact(definition.name, key, values, changed_by))


def data_as_of(dataset: LiveDataset) -> datetime:
    """When the data set was last known to be current.

    A sheet-linked data set is current as of its last successful sync, even when nothing
    changed; a manual one as of its last row change.
    """
    if dataset.source == "sheet" and dataset.last_synced_at is not None:
        return max(dataset.last_synced_at, dataset.updated_at)
    return dataset.updated_at


def is_stale(dataset: LiveDataset, now: datetime, stale_days: int) -> bool:
    """True when the data is older than LIVE_DATA_STALE_DAYS (admin shows a warning)."""
    return now - data_as_of(dataset) > timedelta(days=stale_days)


# Rows by data set name, then key: what placeholders are filled from (pipeline/verified.py).
type LiveSnapshot = Mapping[str, Mapping[str, LiveFact]]


async def load_snapshot(
    repo: LiveDataRepo, datasets: Iterable[str]
) -> dict[str, dict[str, LiveFact]]:
    """Current rows of the named data sets. Unknown names are left out, so placeholders that
    use them stay unresolved."""
    snapshot: dict[str, dict[str, LiveFact]] = {}
    for name in sorted(set(datasets)):
        try:
            snapshot[name] = {f.key: f for f in await repo.list_facts(name)}
        except UnknownDatasetError:
            continue
    return snapshot


# --- CSV import / export (FR-15) ------------------------------------------------------------


@dataclass(frozen=True)
class CsvRow:
    line: int  # line number in the file (the header is line 1)
    key: str
    values: dict[str, Scalar]


@dataclass(frozen=True)
class CsvProblem:
    line: int
    column: str | None
    message: str

    def __str__(self) -> str:
        column = f"{self.column}: " if self.column else ""
        return f"line {self.line}: {column}{self.message}"


@dataclass(frozen=True)
class CsvRead:
    rows: list[CsvRow]
    problems: list[CsvProblem]  # every bad row, not just the first


def read_csv(definition: DatasetDef, text: str) -> CsvRead:
    """Validate a whole CSV (first row = column names) without writing anything."""
    reader = csv.DictReader(io.StringIO(text.removeprefix("\ufeff")))
    if not reader.fieldnames:
        return CsvRead([], [CsvProblem(1, None, "the file is empty")])
    header = [h.strip() for h in reader.fieldnames]
    reader.fieldnames = header
    known = [definition.key_field, *(f.name for f in definition.fields)]
    columns = list(dict.fromkeys(header))
    problems = [CsvProblem(1, c, "unknown column") for c in columns if c not in known]
    problems += [CsvProblem(1, c, "duplicate column") for c in columns if header.count(c) > 1]
    if definition.key_field not in header:
        problems.append(CsvProblem(1, definition.key_field, "key column missing"))
    if problems:
        return CsvRead([], problems)

    rows: list[CsvRow] = []
    seen: dict[str, int] = {}
    for record in reader:
        line = reader.line_num
        if None in record:
            problems.append(CsvProblem(line, None, "more values than columns"))
            continue
        if not any((v or "").strip() for v in record.values()):
            continue  # blank line
        try:
            key, values = parse_row(definition, record)
        except RowError as exc:
            problems.append(CsvProblem(line, exc.column, exc.message))
            continue
        if key in seen:
            problems.append(CsvProblem(line, None, f"duplicate key {key!r} (line {seen[key]})"))
            continue
        seen[key] = line
        rows.append(CsvRow(line, key, values))
    return CsvRead(rows, problems)


def import_changes(
    current: Mapping[str, LiveFact], rows: Sequence[CsvRow]
) -> list[tuple[CsvRow, FactChange]]:
    """What importing `rows` would do to each row. Rows not in the file are kept."""
    out: list[tuple[CsvRow, FactChange]] = []
    for row in rows:
        old = current.get(row.key)
        change: FactChange = (
            "added" if old is None else "unchanged" if dict(old.values) == row.values else "changed"
        )
        out.append((row, change))
    return out


def _cell(value: Scalar | None) -> str:
    return "" if value is None else str(value)


def write_csv(definition: DatasetDef, facts: Iterable[LiveFact]) -> str:
    """The rows as CSV, in the columns import expects, so an export imports unchanged."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([definition.key_field, *(f.name for f in definition.fields)])
    for fact in facts:
        writer.writerow([fact.key, *(_cell(fact.values.get(f.name)) for f in definition.fields)])
    return out.getvalue()
