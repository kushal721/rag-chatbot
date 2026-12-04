"""Google Sheet link details, sync planning, the sync run and the Sheets reader (#26)."""

import base64
import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.livedata.sheets import (
    TOKEN_URL,
    GoogleSheetsReader,
    SheetError,
    SheetReadError,
    cell_text,
    check_column_map,
    default_column_map,
    header_row,
    load_service_account,
    parse_sheet_url,
    plan_sync,
    sync_dataset,
)
from app.repo.live_data import DatasetDef, FieldDef, LiveFact, SheetLink
from tests.fakes import FakeLiveDataRepo, FakeSheets

SHEET_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
PRICES = DatasetDef(
    name="trek_prices",
    title="Trek prices",
    key_field="key",
    fields=(
        FieldDef("trek_name", "text", required=True),
        FieldDef("price_usd", "money", required=True, unit="USD"),
        FieldDef("days", "int"),
        FieldDef("next_start", "date"),
    ),
)
MAP = {"Trek": "key", "Name": "trek_name", "Price (USD)": "price_usd", "Days": "days"}
HEADER: list[Any] = ["Trek", "Name", "Price (USD)", "Days", "Notes"]
T = datetime(2027, 1, 1, tzinfo=UTC)


def fact(key: str, **values: Any) -> LiveFact:
    return LiveFact(key, values, T, "seed")


# --- Link details ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit#gid=0",
        f"https://docs.google.com/spreadsheets/d/{SHEET_ID}",
        f"  {SHEET_ID}  ",
    ],
)
def test_sheet_url(url: str) -> None:
    assert parse_sheet_url(url) == SHEET_ID


def test_published_csv_link_kept_whole() -> None:
    url = "https://docs.google.com/spreadsheets/d/e/2PACX-abc/pub?gid=0&single=true&output=csv"
    assert parse_sheet_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "http://docs.google.com/spreadsheets/d/" + SHEET_ID,
        "https://evil.example/spreadsheets/d/" + SHEET_ID,
        "https://docs.google.com/document/d/" + SHEET_ID,
        "prices",
    ],
)
def test_bad_sheet_url(url: str) -> None:
    with pytest.raises(SheetError):
        parse_sheet_url(url)


@pytest.mark.parametrize(
    ("sheet_range", "row"),
    [("Prices!A1:E50", 1), ("Prices!A3:E", 3), ("'Trek prices'!$B$7:F", 7), ("Prices", 1)],
)
def test_header_row(sheet_range: str, row: int) -> None:
    assert header_row(sheet_range) == row


@pytest.mark.parametrize("sheet_range", ["", "  ", "A!B!C1"])
def test_bad_range(sheet_range: str) -> None:
    with pytest.raises(SheetError):
        header_row(sheet_range)


def test_default_column_map() -> None:
    assert default_column_map(PRICES, ["key", " trek_name", "price", "days"]) == {
        "key": "key",
        "trek_name": "trek_name",
        "days": "days",
    }


@pytest.mark.parametrize(
    ("column_map", "message"),
    [
        ({**MAP, "Colour": "colour"}, "'colour' isn't a column"),
        ({**MAP, "Cost": "price_usd"}, "Two sheet columns"),
        ({"Name": "trek_name", "Price (USD)": "price_usd"}, "key (required)"),
        ({"Trek": "key", "Name": "trek_name"}, "price_usd (required)"),
    ],
)
def test_bad_column_map(column_map: dict[str, str], message: str) -> None:
    with pytest.raises(SheetError, match=message.replace("(", r"\(").replace(")", r"\)")):
        check_column_map(PRICES, column_map)


def test_cell_text() -> None:
    date_field = PRICES.field("next_start")
    assert cell_text(46087, date_field) == "2026-03-06"  # Sheets serial date
    assert cell_text(950.0, None) == "950"
    assert cell_text(950.5, None) == "950.5"
    assert cell_text(True, None) == "TRUE"
    assert cell_text(None, None) == ""
    assert cell_text("06/03/2027", date_field) == "06/03/2027"


# --- Planning -----------------------------------------------------------------------------------


def test_plan_adds_changes_removes_and_skips_bad_rows() -> None:
    rows: list[list[Any]] = [
        HEADER,
        ["abc", "Annapurna", 950, 10, "popular"],
        ["ebc", "Everest", "USD 1,400", 14],  # short row: missing cells are blank
        [],
        ["poon_hill", "Poon Hill", "cheap", 5],
        ["Bad Key", "X", 1, 1],
        ["ebc", "Everest again", 1, 1],
        ["langtang", "Langtang", 690, ""],
    ]
    current = {
        "abc": fact("abc", trek_name="Annapurna", price_usd=950, days=10),
        "ebc": fact("ebc", trek_name="Everest", price_usd=1350, days=14),
        "poon_hill": fact("poon_hill", trek_name="Poon Hill", price_usd=550, days=5),
        "manaslu": fact("manaslu", trek_name="Manaslu", price_usd=1500),
    }
    plan = plan_sync(PRICES, MAP, rows, 3, current)
    assert [(k, c) for k, _, c in plan.upserts] == [
        ("abc", "unchanged"),
        ("ebc", "changed"),
        ("langtang", "added"),
    ]
    assert plan.upserts[1][1] == {"trek_name": "Everest", "price_usd": 1400, "days": 14}
    # poon_hill is in the sheet but invalid: it keeps its last good values.
    assert plan.removals == ["manaslu"]
    assert [p.to_json() for p in plan.problems] == [
        {"row": 7, "column": "Price (USD)", "message": "'cheap' is not an amount of money"},
        {
            "row": 8,
            "column": "Trek",
            "message": "'Bad Key' must be lowercase letters, digits, '_' or '-'"
            " (e.g. abc, abc-2027-03-06)",
        },
        {"row": 9, "column": "Trek", "message": "duplicate key 'ebc' (row 5)"},
    ]
    assert (plan.count("added"), plan.count("changed"), plan.count("unchanged")) == (1, 1, 1)


def test_header_must_have_the_mapped_columns() -> None:
    with pytest.raises(SheetError, match="'Price \\(USD\\)' isn't in the sheet's first row"):
        plan_sync(PRICES, MAP, [["Trek", "Name", "Price", "Days"]], 1, {})
    with pytest.raises(SheetError, match="empty"):
        plan_sync(PRICES, MAP, [], 1, {})


def test_no_valid_rows_keeps_the_data() -> None:
    current = {"abc": fact("abc", trek_name="A", price_usd=1)}
    with pytest.raises(SheetError, match="nothing was changed"):
        plan_sync(PRICES, MAP, [HEADER], 1, current)
    with pytest.raises(SheetError, match="nothing was changed"):
        plan_sync(PRICES, MAP, [HEADER, ["abc", "A", "free", 1]], 1, current)
    assert plan_sync(PRICES, MAP, [HEADER], 1, {}).upserts == []  # nothing to lose


# --- Running a sync -----------------------------------------------------------------------------


@pytest.fixture
async def linked() -> FakeLiveDataRepo:
    repo = FakeLiveDataRepo()
    await repo.create_dataset(PRICES)
    await repo.upsert_fact("trek_prices", "abc", {"trek_name": "A", "price_usd": 900}, "seed")
    await repo.upsert_fact("trek_prices", "old", {"trek_name": "Old", "price_usd": 1}, "seed")
    await repo.link_sheet("trek_prices", SheetLink(SHEET_ID, "Prices!A1:E50", MAP))
    return repo


async def test_sync_applies_and_logs(linked: FakeLiveDataRepo) -> None:
    sheets = FakeSheets()
    sheets.sheets[SHEET_ID] = [HEADER, ["abc", "A", 950, ""], ["ebc", "E", 1350, 14], ["x!", 1, 1]]
    dataset = await linked.get_dataset("trek_prices")
    assert dataset is not None
    report = await sync_dataset(linked, sheets, dataset)
    assert (report.status, report.added, report.changed, report.removed) == ("partial", 1, 1, 1)
    assert sheets.reads == [(SHEET_ID, "Prices!A1:E50")]
    assert sorted(linked.facts["trek_prices"]) == ["abc", "ebc"]
    assert linked.facts["trek_prices"]["abc"].updated_by == "sheet_sync"
    history = await linked.history("trek_prices")
    assert {h.changed_by for h in history[:3]} == {"sheet_sync"}

    [run] = await linked.sync_runs("trek_prices")
    assert (run.status, run.added, run.changed, run.removed) == ("partial", 1, 1, 1)
    assert run.errors[0]["row"] == 4
    after = await linked.get_dataset("trek_prices")
    assert after is not None
    assert (after.last_sync_status, after.last_synced_at) == ("partial", linked.clock.now())


async def test_unreadable_sheet_changes_nothing(linked: FakeLiveDataRepo) -> None:
    sheets = FakeSheets()
    sheets.sheets[SHEET_ID] = SheetReadError("The sheet isn't shared with sync@…")
    dataset = await linked.get_dataset("trek_prices")
    assert dataset is not None
    before = dict(linked.facts["trek_prices"])
    report = await sync_dataset(linked, sheets, dataset)
    assert report.status == "failed"
    assert linked.facts["trek_prices"] == before
    [run] = await linked.sync_runs("trek_prices")
    assert run.status == "failed"
    assert run.errors == [
        {"row": None, "column": None, "message": "The sheet isn't shared with sync@…"}
    ]
    after = await linked.get_dataset("trek_prices")
    assert after is not None
    assert (after.last_sync_status, after.last_synced_at) == ("failed", None)


async def test_sync_needs_a_link() -> None:
    repo = FakeLiveDataRepo()
    dataset = await repo.create_dataset(PRICES)
    with pytest.raises(ValueError, match="isn't linked"):
        await sync_dataset(repo, FakeSheets(), dataset)


# --- Reader ---------------------------------------------------------------------------------------


def service_account() -> dict[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return {"client_email": "sync@demo.iam.gserviceaccount.com", "private_key": pem}


def test_load_service_account() -> None:
    info = {"client_email": "a@b", "private_key": "k", "type": "service_account"}
    text = json.dumps(info)
    assert load_service_account(text, None) == info
    assert load_service_account(None, base64.b64encode(text.encode()).decode()) == info
    assert load_service_account(None, None) is None
    with pytest.raises(ValueError):
        load_service_account('{"client_email": "a@b"}', None)


VALUES = f"https://sheets.googleapis.com/v4/spreadsheets/{SHEET_ID}/values/Prices%21A1%3AE50"


@respx.mock
async def test_reader_gets_a_token_once_and_reads_values() -> None:
    token = respx.post(TOKEN_URL).respond(json={"access_token": "t1", "expires_in": 3600})
    values = respx.get(VALUES).respond(json={"values": [HEADER, ["abc", "A", 950, 10]]})
    async with httpx.AsyncClient() as http:
        reader = GoogleSheetsReader(http, service_account())
        assert await reader.read(SHEET_ID, "Prices!A1:E50") == [HEADER, ["abc", "A", 950, 10]]
        await reader.read(SHEET_ID, "Prices!A1:E50")
    assert token.call_count == 1
    request = values.calls.last.request
    assert request.headers["Authorization"] == "Bearer t1"
    assert request.url.params["valueRenderOption"] == "UNFORMATTED_VALUE"
    assert request.url.params["dateTimeRenderOption"] == "SERIAL_NUMBER"
    assert reader.service_account_email == "sync@demo.iam.gserviceaccount.com"


@respx.mock
@pytest.mark.parametrize(
    ("status", "message"),
    [(403, "isn't shared with sync@demo"), (404, "No sheet"), (400, "range"), (500, "500")],
)
async def test_reader_errors(status: int, message: str) -> None:
    respx.post(TOKEN_URL).respond(json={"access_token": "t1", "expires_in": 3600})
    respx.get(VALUES).respond(status_code=status)
    async with httpx.AsyncClient() as http:
        reader = GoogleSheetsReader(http, service_account())
        with pytest.raises(SheetReadError, match=message):
            await reader.read(SHEET_ID, "Prices!A1:E50")


@respx.mock
async def test_reader_token_refused_or_network_down() -> None:
    respx.post(TOKEN_URL).respond(status_code=400)
    async with httpx.AsyncClient() as http:
        with pytest.raises(SheetReadError, match="refused"):
            await GoogleSheetsReader(http, service_account()).read(SHEET_ID, "Prices")
    respx.post(TOKEN_URL).mock(side_effect=httpx.ConnectError("down"))
    async with httpx.AsyncClient() as http:
        with pytest.raises(SheetReadError, match="Can't reach"):
            await GoogleSheetsReader(http, service_account()).read(SHEET_ID, "Prices")


async def test_reader_without_service_account() -> None:
    async with httpx.AsyncClient() as http:
        reader = GoogleSheetsReader(http, None)
        assert reader.service_account_email is None
        with pytest.raises(SheetReadError, match="GOOGLE_SERVICE_ACCOUNT_JSON"):
            await reader.read(SHEET_ID, "Prices")


@respx.mock
async def test_reader_published_csv() -> None:
    url = "https://docs.google.com/spreadsheets/d/e/2PACX-abc/pub?output=csv"
    respx.get(url).respond(text='Trek,Name\nabc,"Annapurna, Base Camp"\n')
    async with httpx.AsyncClient() as http:
        reader = GoogleSheetsReader(http, None)
        assert await reader.read(url, "ignored") == [
            ["Trek", "Name"],
            ["abc", "Annapurna, Base Camp"],
        ]
        respx.get(url).respond(status_code=404)
        with pytest.raises(SheetReadError, match="404"):
            await reader.read(url, "ignored")
