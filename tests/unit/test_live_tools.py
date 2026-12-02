"""LLM live-data tools and L# sources (app/livedata/tools.py)."""

import json
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.livedata.tools import (
    GET_LIVE_FACTS,
    LIST_LIVE_DATASETS,
    MAX_ROWS,
    LiveTools,
    fact_ids,
)
from app.llm import ToolCall
from app.repo.live_data import DatasetDef, FieldDef
from tests.fakes import KATHMANDU, FakeLiveDataRepo, FixedClock

TZ = ZoneInfo("Asia/Kathmandu")
PRICES = DatasetDef(
    name="trek_prices",
    title="Trek prices",
    description="Price per trek",
    key_field="key",
    fields=(
        FieldDef("trek_name", "text", required=True),
        FieldDef("price_usd", "money", required=True, unit="USD"),
        FieldDef("includes", "text"),
    ),
)
DEPARTURES = DatasetDef(
    name="departures",
    title="Departures",
    key_field="key",
    fields=(
        FieldDef("trek", "text"),
        FieldDef("date", "date"),
        FieldDef("seats_left", "int", unit="seats"),
    ),
)


@pytest.fixture
async def repo() -> FakeLiveDataRepo:
    # 23:30 UTC on 4 Jan is already 5 Jan in Kathmandu.
    repo = FakeLiveDataRepo(FixedClock(datetime(2027, 1, 5, 5, 15, tzinfo=KATHMANDU)))
    await repo.create_dataset(PRICES)
    await repo.create_dataset(DEPARTURES)
    await repo.upsert_fact(
        "trek_prices", "abc", {"trek_name": "Annapurna Base Camp", "price_usd": 950}, "seed"
    )
    await repo.upsert_fact(
        "trek_prices", "ebc", {"trek_name": "Everest Base Camp", "price_usd": 1450}, "seed"
    )
    for key, trek, day, seats in [
        ("abc-2027-03-06", "abc", "2027-03-06", 6),
        ("abc-2027-03-20", "abc", "2027-03-20", 2),
        ("ebc-2027-03-10", "ebc", "2027-03-10", 0),
    ]:
        await repo.upsert_fact(
            "departures", key, {"trek": trek, "date": day, "seats_left": seats}, "seed"
        )
    return repo


async def get(tools: LiveTools, **arguments: Any) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(await tools.call(ToolCall("c1", GET_LIVE_FACTS, arguments)))
    return result


async def test_definitions_describe_datasets(repo: FakeLiveDataRepo) -> None:
    listing, getter = await LiveTools(repo, TZ).definitions()
    assert listing.name == LIST_LIVE_DATASETS
    assert getter.name == GET_LIVE_FACTS
    assert getter.parameters["properties"]["dataset"]["enum"] == ["departures", "trek_prices"]
    assert getter.parameters["required"] == ["dataset"]
    assert getter.parameters["properties"]["filters"]["type"] == "array"
    assert (
        "- trek_prices (Trek prices): Price per trek Key: key. "
        "Fields: trek_name (text), price_usd (money, USD), includes (text)."
    ) in getter.description
    assert "- departures (Departures) Key: key." in getter.description


def no_free_form_objects(schema: object) -> bool:
    """True when every object schema has fixed properties (what Gemini accepts)."""
    if isinstance(schema, dict):
        if schema.get("type") == "object" and "additionalProperties" in schema:
            return False
        return all(no_free_form_objects(v) for v in schema.values())
    if isinstance(schema, list):
        return all(no_free_form_objects(v) for v in schema)
    return True


async def test_schemas_fit_gemini_subset(repo: FakeLiveDataRepo) -> None:
    for tool in await LiveTools(repo, TZ).definitions():
        assert no_free_form_objects(tool.parameters)
        filters = tool.parameters["properties"].get("filters", {"type": "array"})
        assert filters["type"] != "object"


async def test_list_live_datasets(repo: FakeLiveDataRepo) -> None:
    tools = LiveTools(repo, TZ)
    result = json.loads(await tools.call(ToolCall("c1", LIST_LIVE_DATASETS, {})))
    prices = next(d for d in result["datasets"] if d["name"] == "trek_prices")
    assert prices == {
        "name": "trek_prices",
        "title": "Trek prices",
        "description": "Price per trek",
        "key_field": "key",
        "fields": [
            {"name": "trek_name", "type": "text"},
            {"name": "price_usd", "type": "money", "unit": "USD"},
            {"name": "includes", "type": "text"},
        ],
    }
    assert tools.sources == []  # no row values, so no L# source


async def test_get_by_key_returns_row_with_source(repo: FakeLiveDataRepo) -> None:
    tools = LiveTools(repo, TZ)
    result = await get(tools, dataset="trek_prices", key="abc")
    assert result["rows"] == [
        {
            "source": "L1",
            "key": "abc",
            "trek_name": "Annapurna Base Camp",
            "price_usd": 950,
            "includes": None,
            "updated_at": "2027-01-05",
        }
    ]
    assert result["total"] == 1
    [source] = tools.sources
    assert (source.id, source.dataset, source.title, source.key) == (
        "L1",
        "trek_prices",
        "Trek prices",
        "abc",
    )
    assert source.values == {"trek_name": "Annapurna Base Camp", "price_usd": 950}
    assert source.fact_ids() == ["trek_prices:abc:trek_name", "trek_prices:abc:price_usd"]


async def test_updated_at_in_business_timezone(repo: FakeLiveDataRepo) -> None:
    repo.clock = FixedClock(datetime(2027, 1, 4, 23, 30, tzinfo=ZoneInfo("UTC")))
    await repo.upsert_fact("trek_prices", "abc", {"trek_name": "ABC", "price_usd": 990}, "admin")
    result = await get(LiveTools(repo, TZ), dataset="trek_prices", key="abc")
    assert result["rows"][0]["updated_at"] == "2027-01-05"


async def test_key_match_ignores_case(repo: FakeLiveDataRepo) -> None:
    result = await get(LiveTools(repo, TZ), dataset="trek_prices", key=" ABC ")
    assert [r["key"] for r in result["rows"]] == ["abc"]


def pair(field: str, value: object) -> dict[str, object]:
    return {"field": field, "value": value}


async def test_filters(repo: FakeLiveDataRepo) -> None:
    tools = LiveTools(repo, TZ)
    abc = await get(tools, dataset="departures", filters=[pair("trek", "ABC")])
    assert [r["key"] for r in abc["rows"]] == ["abc-2027-03-06", "abc-2027-03-20"]
    full = await get(tools, dataset="departures", filters=[pair("seats_left", "0")])
    assert [r["key"] for r in full["rows"]] == ["ebc-2027-03-10"]
    by_date = await get(tools, dataset="departures", filters=[pair("date", "20/03/2027")])
    assert [r["key"] for r in by_date["rows"]] == ["abc-2027-03-20"]
    both = await get(
        tools, dataset="departures", filters=[pair("trek", "abc"), pair("seats_left", 2)]
    )
    assert [r["key"] for r in both["rows"]] == ["abc-2027-03-20"]
    by_price = await get(tools, dataset="trek_prices", filters=[pair("price_usd", "USD 1,450")])
    assert [r["key"] for r in by_price["rows"]] == ["ebc"]
    by_key = await get(tools, dataset="departures", filters=[pair("key", "ebc-2027-03-10")])
    assert by_key["total"] == 1


async def test_filters_as_object_also_accepted(repo: FakeLiveDataRepo) -> None:
    result = await get(LiveTools(repo, TZ), dataset="departures", filters={"trek": "abc"})
    assert result["total"] == 2


async def test_whole_dataset(repo: FakeLiveDataRepo) -> None:
    result = await get(LiveTools(repo, TZ), dataset="departures")
    assert result["total"] == 3
    assert [r["source"] for r in result["rows"]] == ["L1", "L2", "L3"]


async def test_no_match_lists_existing_values(repo: FakeLiveDataRepo) -> None:
    tools = LiveTools(repo, TZ)
    result = await get(tools, dataset="trek_prices", key="mustang")
    assert (result["rows"], result["total"]) == ([], 0)
    assert result["message"] == "No matching rows. Filters match exact values."
    assert result["existing_values"] == {"key": ["abc", "ebc"]}
    assert tools.sources == []

    guessed = await get(tools, dataset="departures", filters=[pair("trek", "Annapurna")])
    assert guessed["existing_values"] == {"trek": ["abc", "ebc"]}


async def test_same_row_keeps_its_source_id(repo: FakeLiveDataRepo) -> None:
    tools = LiveTools(repo, TZ, first_id=3)  # L1, L2 already used by filled placeholders
    await get(tools, dataset="trek_prices", key="abc")
    await get(tools, dataset="trek_prices")
    await get(tools, dataset="trek_prices", key="abc")
    assert [(s.id, s.key) for s in tools.sources] == [("L3", "abc"), ("L4", "ebc")]
    assert fact_ids(tools.sources) == [
        "trek_prices:abc:trek_name",
        "trek_prices:abc:price_usd",
        "trek_prices:ebc:trek_name",
        "trek_prices:ebc:price_usd",
    ]


async def test_row_changed_mid_request_gets_new_source(repo: FakeLiveDataRepo) -> None:
    tools = LiveTools(repo, TZ)
    await get(tools, dataset="trek_prices", key="abc")
    repo.clock.advance(timedelta(minutes=1))
    await repo.upsert_fact("trek_prices", "abc", {"trek_name": "ABC", "price_usd": 990}, "admin")
    result = await get(tools, dataset="trek_prices", key="abc")
    assert result["rows"][0]["source"] == "L2"
    assert [s.values["price_usd"] for s in tools.sources] == [950, 990]


async def test_row_limit(repo: FakeLiveDataRepo) -> None:
    for i in range(MAX_ROWS + 5):
        await repo.upsert_fact("departures", f"x-{i:02}", {"trek": "x", "seats_left": i}, "seed")
    tools = LiveTools(repo, TZ)
    result = await get(tools, dataset="departures", filters=[pair("trek", "x")])
    assert len(result["rows"]) == MAX_ROWS
    assert result["total"] == MAX_ROWS + 5
    assert "first 20 of 25" in result["message"]
    assert len(tools.sources) == MAX_ROWS


@pytest.mark.parametrize(
    ("arguments", "error"),
    [
        ({}, "Unknown dataset None"),
        ({"dataset": "weather"}, "Unknown dataset 'weather'. Known: departures, trek_prices."),
        ({"dataset": "departures", "filters": [pair("price", 1)]}, "price: not a field of"),
        ({"dataset": "departures", "filters": [pair("seats_left", "few")]}, "not a whole number"),
        ({"dataset": "departures", "filters": [pair("date", "soon")]}, "not a date"),
        ({"dataset": "departures", "filters": [pair("trek", "")]}, "empty filter value"),
        ({"dataset": "departures", "filters": [pair("trek", ["abc"])]}, "text or numbers"),
        ({"dataset": "departures", "filters": [pair("trek", True)]}, "text or numbers"),
        ({"dataset": "departures", "filters": [pair("trek", None)]}, "text or numbers"),
        ({"dataset": "departures", "filters": "trek=abc"}, "filters must be a list"),
        ({"dataset": "departures", "filters": [{"value": "abc"}]}, "filters must be a list"),
        ({"dataset": "departures", "filters": ["trek"]}, "filters must be a list"),
    ],
)
async def test_bad_arguments_return_error(
    repo: FakeLiveDataRepo, arguments: dict[str, Any], error: str
) -> None:
    tools = LiveTools(repo, TZ)
    result = await get(tools, **arguments)
    assert error in result["error"]
    assert tools.sources == []


async def test_unknown_tool(repo: FakeLiveDataRepo) -> None:
    result = json.loads(await LiveTools(repo, TZ).call(ToolCall("c1", "get_weather", {})))
    assert result == {"error": "Unknown tool 'get_weather'."}


async def test_datasets_loaded_once_per_question(repo: FakeLiveDataRepo) -> None:
    tools = LiveTools(repo, TZ)
    await tools.definitions()
    await repo.create_dataset(DatasetDef("offers", "Offers", "key", (FieldDef("t", "text"),)))
    result = json.loads(await tools.call(ToolCall("c1", LIST_LIVE_DATASETS, {})))
    assert "offers" not in [d["name"] for d in result["datasets"]]


async def test_non_ascii_kept_readable(repo: FakeLiveDataRepo) -> None:
    await repo.upsert_fact("trek_prices", "abc", {"trek_name": "अन्नपूर्ण", "price_usd": 950}, "a")
    call = ToolCall("c1", GET_LIVE_FACTS, {"dataset": "trek_prices"})
    text = await LiveTools(repo, TZ).call(call)
    assert "अन्नपूर्ण" in text
