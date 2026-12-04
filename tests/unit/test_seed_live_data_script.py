"""scripts/seed_live_data.py with the fake repo, and the committed seed data."""

from pathlib import Path

import pytest

from app.config import Settings
from scripts.seed_live_data import load_seed, run
from tests.fakes import FakeLiveDataRepo

SEED = Path(__file__).resolve().parents[2] / "data" / "seed"

DEFINITIONS = """
- name: trek_prices
  title: Trek prices
  key_field: key
  fields:
    - {name: trek_name, type: text, required: true}
    - {name: price_usd, type: money, required: true, unit: USD}
"""


def write_seed(folder: Path, csv: str, definitions: str = DEFINITIONS) -> Path:
    (folder / "live_datasets.yaml").write_text(definitions, encoding="utf-8")
    (folder / "trek_prices.csv").write_text(csv, encoding="utf-8")
    return folder


def test_committed_seed_is_valid() -> None:
    sets = {s.definition.name: s for s in load_seed(SEED)}
    assert sorted(sets) == ["booking_terms", "departures", "offers", "permit_fees", "trek_prices"]
    prices = dict(sets["trek_prices"].rows)
    assert sorted(prices) == ["abc", "ebc", "langtang", "manaslu", "poon_hill"]
    assert prices["abc"]["price_usd"] == 950
    assert prices["abc"]["days"] == 10
    departures = dict(sets["departures"].rows)
    assert departures["ebc-2027-04-02"]["seats_left"] == 0
    assert departures["ebc-2027-04-02"]["date"] == "2027-04-02"
    fees = dict(sets["permit_fees"].rows)
    assert fees["acap"] == {"permit_name": fees["acap"]["permit_name"], "fee_npr": 3000}
    assert fees["manaslu_rap"]["fee_usd"] == 100
    assert dict(sets["offers"].rows)["group4"]["discount_percent"] == 10
    assert dict(sets["booking_terms"].rows)["standard"]["deposit_percent"] == 20


async def test_seed_creates_then_is_idempotent(capsys: pytest.CaptureFixture[str]) -> None:
    repo = FakeLiveDataRepo()
    assert await run([str(SEED)], repo=repo) == 0
    out = capsys.readouterr().out
    assert "created  trek_prices: 5 added, 0 changed, 0 unchanged" in out
    assert "created  departures: 7 added" in out
    assert "Done: 5 data set(s)." in out
    assert [d.name for d in await repo.list_datasets()] == [
        "booking_terms",
        "departures",
        "offers",
        "permit_fees",
        "trek_prices",
    ]
    history = await repo.history("trek_prices")
    assert {h.changed_by for h in history} == {"seed"}

    assert await run([str(SEED)], repo=repo) == 0
    assert "exists   trek_prices: 0 added, 0 changed, 5 unchanged" in capsys.readouterr().out
    assert len(await repo.history("trek_prices")) == 5


async def test_seed_updates_changed_rows_and_keeps_others(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = FakeLiveDataRepo()
    write_seed(tmp_path, "key,trek_name,price_usd\nabc,ABC,950\nebc,EBC,1450\n")
    await run([str(tmp_path)], repo=repo)
    write_seed(tmp_path, "key,trek_name,price_usd\nabc,ABC,990\n")
    await run([str(tmp_path)], repo=repo)
    assert "0 added, 1 changed, 0 unchanged" in capsys.readouterr().out
    facts = {f.key: f.values["price_usd"] for f in await repo.list_facts("trek_prices")}
    assert facts == {"abc": 990, "ebc": 1450}


@pytest.mark.parametrize(
    ("csv", "message"),
    [
        ("key,trek_name,price_usd\nabc,ABC,cheap\n", "trek_prices.csv line 2: price_usd:"),
        ("key,trek_name,price_usd\nabc,ABC,950\nabc,ABC,990\n", "line 3: duplicate key 'abc'"),
        ("key,trek_name,price_usd\nabc,ABC,950,extra\n", "line 2: more values than columns"),
        ("key,trek_name,price_usd,days\nabc,ABC,950,10\n", "days: unknown column"),
        ("key,trek_name,price_usd\nabc,,950\n", "trek_name: missing"),
    ],
)
async def test_invalid_rows_write_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], csv: str, message: str
) -> None:
    repo = FakeLiveDataRepo()
    write_seed(tmp_path, csv)
    assert await run([str(tmp_path)], repo=repo) == 2
    assert message in capsys.readouterr().err
    assert await repo.list_datasets() == []


@pytest.mark.parametrize(
    ("definitions", "message"),
    [
        ("name: x", "expected a list of data sets"),
        ("- {name: trek_prices, title: T}", "bad data set definition"),
        (
            "- {name: Trek, title: T, key_field: key, fields: [{name: a, type: text}]}",
            "bad data set definition",
        ),
        (
            "- {name: offers, title: T, key_field: key, fields: [{name: a, type: text}]}",
            "offers.csv not found",
        ),
    ],
)
async def test_invalid_definitions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], definitions: str, message: str
) -> None:
    write_seed(tmp_path, "key,trek_name,price_usd\n", definitions)
    assert await run([str(tmp_path)], repo=FakeLiveDataRepo()) == 2
    assert message in capsys.readouterr().err


async def test_missing_definitions_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert await run([str(tmp_path)], repo=FakeLiveDataRepo()) == 2
    assert "live_datasets.yaml not found" in capsys.readouterr().err


async def test_database_url_required(capsys: pytest.CaptureFixture[str]) -> None:
    assert await run([str(SEED), "--test"], Settings(_env_file=None)) == 2  # type: ignore[call-arg]
    assert "TEST_DATABASE_URL is not set." in capsys.readouterr().err
