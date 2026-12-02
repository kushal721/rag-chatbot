"""Live data validation, writes and staleness (app/livedata/service.py)."""

import uuid
from datetime import datetime, timedelta

import pytest

from app.livedata.service import (
    RowError,
    data_as_of,
    is_stale,
    parse_row,
    parse_value,
    put_row,
)
from app.repo.live_data import DatasetDef, FieldDef, FieldType, LiveDataset
from tests.fakes import KATHMANDU, FakeLiveDataRepo

DEPARTURES = DatasetDef(
    name="departures",
    title="Departures",
    key_field="key",
    fields=(
        FieldDef("trek", "text", required=True),
        FieldDef("date", "date", required=True),
        FieldDef("seats_left", "int", required=True),
        FieldDef("guide_language", "text"),
    ),
)
NOW = datetime(2027, 1, 9, 10, 0, tzinfo=KATHMANDU)


def f(kind: FieldType) -> FieldDef:
    return FieldDef("x", kind)


@pytest.mark.parametrize(
    ("kind", "raw", "expected"),
    [
        ("text", "  Annapurna  ", "Annapurna"),
        ("int", "14", 14),
        ("int", "1,200", 1200),
        ("int", "10.0", 10),
        ("number", "10", 10),
        ("number", "12.5", 12.5),
        ("number", "1,200.5", 1200.5),
        ("money", "950", 950),
        ("money", "$950", 950),
        ("money", "USD 950", 950),
        ("money", "usd950", 950),
        ("money", "Rs 3,000", 3000),
        ("money", "Rs. 3,000", 3000),
        ("money", "NPR 3,000", 3000),
        ("money", "950.50 USD", 950.5),
        ("money", "950.00", 950),
        ("money", "12.345", 12.35),
        ("money", "€ 12.345", 12.35),
        ("date", "2027-03-06", "2027-03-06"),
        ("date", "06/03/2027", "2027-03-06"),
        ("date", "6/3/2027", "2027-03-06"),
    ],
)
def test_parse_value(kind: FieldType, raw: str, expected: object) -> None:
    value = parse_value(f(kind), raw)
    assert value == expected
    assert type(value) is type(expected)


@pytest.mark.parametrize("kind", ["text", "int", "number", "money", "date"])
def test_blank_is_none(kind: FieldType) -> None:
    assert parse_value(f(kind), "   ") is None


@pytest.mark.parametrize(
    ("kind", "raw"),
    [
        ("int", "ten"),
        ("int", "10.5"),
        ("int", "-3"),
        ("int", "1,20"),
        ("number", "12%"),
        ("number", "1.2.3"),
        ("money", "abc950"),
        ("money", "950 dollars"),
        ("money", "$-950"),
        ("money", "free"),
        ("date", "2027-02-30"),
        ("date", "31/02/2027"),
        ("date", "03/2027"),
        ("date", "March 6"),
        ("date", "2027-03-06T10:00"),
    ],
)
def test_invalid_values(kind: FieldType, raw: str) -> None:
    with pytest.raises(RowError) as exc:
        parse_value(f(kind), raw)
    assert exc.value.column == "x"
    assert raw.strip() in exc.value.message


def test_parse_row() -> None:
    key, values = parse_row(
        DEPARTURES,
        {"key": "abc-2027-03-06", "trek": "abc", "date": "06/03/2027", "seats_left": "6"},
    )
    assert key == "abc-2027-03-06"
    assert values == {"trek": "abc", "date": "2027-03-06", "seats_left": 6}


def test_blank_optional_left_out() -> None:
    raw = {"key": "a", "trek": "abc", "date": "2027-03-06", "seats_left": "0", "guide_language": ""}
    assert "guide_language" not in parse_row(DEPARTURES, raw)[1]


@pytest.mark.parametrize(
    ("raw", "column", "message"),
    [
        ({"trek": "abc", "date": "2027-03-06", "seats_left": "6"}, "key", "missing"),
        ({"key": "ABC", "trek": "abc", "date": "2027-03-06", "seats_left": "6"}, "key", "lower"),
        ({"key": "a b", "trek": "abc", "date": "2027-03-06", "seats_left": "6"}, "key", "lower"),
        ({"key": "a", "trek": " ", "date": "2027-03-06", "seats_left": "6"}, "trek", "missing"),
        ({"key": "a", "trek": "abc", "date": "2027-03-06"}, "seats_left", "missing"),
        ({"key": "a", "trek": "abc", "date": "x", "seats_left": "6"}, "date", "not a date"),
        (
            {"key": "a", "trek": "abc", "date": "2027-03-06", "seats_left": "6", "price": "1"},
            "price",
            "unknown column",
        ),
    ],
)
def test_parse_row_errors(raw: dict[str, str], column: str, message: str) -> None:
    with pytest.raises(RowError) as exc:
        parse_row(DEPARTURES, raw)
    assert exc.value.column == column
    assert message in exc.value.message


async def test_put_row_validates_then_writes() -> None:
    repo = FakeLiveDataRepo()
    await repo.create_dataset(DEPARTURES)
    raw = {"key": "abc-1", "trek": "abc", "date": "2027-03-06", "seats_left": "6"}
    first = await put_row(repo, DEPARTURES, raw, "admin")
    again = await put_row(repo, DEPARTURES, raw, "admin")
    assert (first.key, first.change, again.change) == ("abc-1", "added", "unchanged")

    with pytest.raises(RowError):
        await put_row(repo, DEPARTURES, {**raw, "seats_left": "many"}, "admin")
    assert dict((await repo.list_facts("departures"))[0].values)["seats_left"] == 6


def dataset(
    updated: datetime, *, source: str = "manual", synced: datetime | None = None
) -> LiveDataset:
    return LiveDataset(
        uuid.uuid4(),
        DEPARTURES,
        source,  # type: ignore[arg-type]
        updated_at=updated,
        last_synced_at=synced,
    )


def test_stale_after_stale_days() -> None:
    assert not is_stale(dataset(NOW - timedelta(days=14)), NOW, 14)
    assert is_stale(dataset(NOW - timedelta(days=14, seconds=1)), NOW, 14)


def test_sheet_dataset_current_as_of_last_sync() -> None:
    old = NOW - timedelta(days=30)
    synced = NOW - timedelta(minutes=15)
    sheet = dataset(old, source="sheet", synced=synced)
    assert data_as_of(sheet) == synced
    assert not is_stale(sheet, NOW, 14)
    # A manual data set ignores an old sync time (e.g. after unlinking).
    assert data_as_of(dataset(old, synced=synced)) == old
    assert data_as_of(dataset(synced, source="sheet", synced=old)) == synced


def test_dataset_definition_validation() -> None:
    text = FieldDef("trek", "text")
    with pytest.raises(ValueError, match="name"):
        DatasetDef("Trek Prices", "T", "key", (text,))
    with pytest.raises(ValueError, match="title"):
        DatasetDef("trek_prices", " ", "key", (text,))
    with pytest.raises(ValueError, match="no fields"):
        DatasetDef("trek_prices", "T", "key", ())
    with pytest.raises(ValueError, match="duplicate"):
        DatasetDef("trek_prices", "T", "key", (text, text))
    with pytest.raises(ValueError, match="also a field"):
        DatasetDef("trek_prices", "T", "trek", (text,))
    with pytest.raises(ValueError, match="field name"):
        DatasetDef("trek_prices", "T", "key", (FieldDef("Price USD", "money"),))
    with pytest.raises(ValueError, match="unknown type"):
        DatasetDef("trek_prices", "T", "key", (FieldDef("p", "currency"),))  # type: ignore[arg-type]
