"""CSV import validation, import preview and export (#25, FR-15)."""

from datetime import UTC, datetime

from app.livedata.service import CsvProblem, import_changes, read_csv, write_csv
from app.repo.live_data import DatasetDef, FieldDef, LiveFact

PRICES = DatasetDef(
    name="trek_prices",
    title="Trek prices",
    key_field="key",
    fields=(
        FieldDef("trek_name", "text", required=True),
        FieldDef("price_usd", "money", required=True, unit="USD"),
        FieldDef("days", "int", unit="days"),
    ),
)

HEADER = "key,trek_name,price_usd,days\n"
T = datetime(2027, 1, 1, tzinfo=UTC)


def test_reads_valid_rows() -> None:
    read = read_csv(PRICES, "﻿" + HEADER + "abc,Annapurna,$950,10\n\nebc, Everest ,1350.5,\n")
    assert read.problems == []
    assert [(r.line, r.key, r.values) for r in read.rows] == [
        (2, "abc", {"trek_name": "Annapurna", "price_usd": 950, "days": 10}),
        (4, "ebc", {"trek_name": "Everest", "price_usd": 1350.5}),
    ]


def test_columns_in_any_order_and_optional_columns_left_out() -> None:
    read = read_csv(PRICES, "price_usd, key ,trek_name\n950,abc,Annapurna\n")
    assert read.problems == []
    assert read.rows[0].values == {"trek_name": "Annapurna", "price_usd": 950}


def test_every_bad_row_is_reported() -> None:
    text = (
        HEADER
        + "abc,Annapurna,cheap,10\nABC!,x,1,1\nebc,,1,1\nabc2,A,1,1,extra\nebc,E,1,1\nebc,E,2,1\n"
    )
    read = read_csv(PRICES, text)
    assert [str(p) for p in read.problems] == [
        "line 2: price_usd: 'cheap' is not an amount of money",
        "line 3: key: 'ABC!' must be lowercase letters, digits, '_' or '-'"
        " (e.g. abc, abc-2027-03-06)",
        "line 4: trek_name: missing",
        "line 5: more values than columns",
        "line 7: duplicate key 'ebc' (line 6)",
    ]
    assert [r.key for r in read.rows] == ["ebc"]


def test_header_problems_stop_before_rows() -> None:
    read = read_csv(PRICES, "trek_name,price_usd,colour,colour\nA,1,red,blue\n")
    assert read.rows == []
    assert read.problems == [
        CsvProblem(1, "colour", "unknown column"),
        CsvProblem(1, "colour", "duplicate column"),
        CsvProblem(1, "key", "key column missing"),
    ]
    assert read_csv(PRICES, "").problems == [CsvProblem(1, None, "the file is empty")]


def test_import_changes() -> None:
    current = {
        "abc": LiveFact("abc", {"trek_name": "Annapurna", "price_usd": 950}, T, "seed"),
        "ebc": LiveFact("ebc", {"trek_name": "Everest", "price_usd": 1350}, T, "seed"),
    }
    read = read_csv(
        PRICES, HEADER + "abc,Annapurna,950,\nebc,Everest,1400,\nmanaslu,Manaslu,1500,\n"
    )
    assert [(r.key, c) for r, c in import_changes(current, read.rows)] == [
        ("abc", "unchanged"),
        ("ebc", "changed"),
        ("manaslu", "added"),
    ]


def test_export_imports_unchanged() -> None:
    facts = [
        LiveFact(
            "abc", {"trek_name": "Annapurna, Base Camp", "price_usd": 950.5, "days": 10}, T, None
        ),
        LiveFact("ebc", {"trek_name": 'Everest "EBC"', "price_usd": 1350}, T, None),
    ]
    text = write_csv(PRICES, facts)
    assert text.splitlines()[0] == "key,trek_name,price_usd,days"
    assert text.splitlines()[2] == 'ebc,"Everest ""EBC""",1350,'
    read = read_csv(PRICES, text)
    assert read.problems == []
    current = {f.key: f for f in facts}
    assert {c for _, c in import_changes(current, read.rows)} == {"unchanged"}
