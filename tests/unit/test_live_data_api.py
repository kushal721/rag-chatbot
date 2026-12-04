"""Live data management API (#25; FR-15, FR-17)."""

import asyncio
import dataclasses
from collections.abc import Iterator
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import create_app
from tests.admin_support import add_group, admin_client, admin_settings, seed_prices
from tests.fakes import FakeRepo, FixedClock

NEW_SET = {
    "name": "permit_fees",
    "title": "Permit fees",
    "description": "Fees per permit",
    "key_field": "permit",
    "fields": [
        {"name": "permit_name", "type": "text", "required": True},
        {"name": "fee_npr", "type": "money", "unit": "NPR"},
    ],
}


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
async def repos(clock: FixedClock) -> FakeRepo:
    repos = FakeRepo()
    repos.live_data.clock = clock
    await seed_prices(repos)
    return repos


@pytest.fixture
def app() -> FastAPI:
    return create_app(admin_settings())


@pytest.fixture
def client(app: FastAPI, repos: FakeRepo, clock: FixedClock) -> Iterator[TestClient]:
    with admin_client(app, repos, clock) as c:
        yield c


def link_to_sheet(repos: FakeRepo, name: str = "trek_prices") -> None:
    data = repos.live_data.datasets[name]
    repos.live_data.datasets[name] = dataclasses.replace(data, source="sheet")


def test_list_datasets(client: TestClient, repos: FakeRepo) -> None:
    [prices] = client.get("/admin/live").json()["items"]
    assert (prices["name"], prices["source"], prices["rows"], prices["stale"]) == (
        "trek_prices",
        "manual",
        1,
        False,
    )
    assert prices["key_field"] == "key"
    assert [f["name"] for f in prices["fields"]] == ["trek_name", "price_usd", "days"]
    assert prices["fields"][1] == {
        "name": "price_usd",
        "type": "money",
        "required": False,
        "unit": "USD",
    }

    data = repos.live_data.datasets["trek_prices"]
    old = data.updated_at - timedelta(days=15)
    repos.live_data.datasets["trek_prices"] = dataclasses.replace(data, updated_at=old)
    assert client.get("/admin/live").json()["items"][0]["stale"] is True


def test_create_dataset(client: TestClient) -> None:
    response = client.post("/admin/live", json=NEW_SET)
    assert response.status_code == 201, response.text
    created = response.json()
    assert (created["name"], created["rows"], created["source"]) == ("permit_fees", 0, "manual")
    assert [d["name"] for d in client.get("/admin/live").json()["items"]] == [
        "permit_fees",
        "trek_prices",
    ]
    assert client.post("/admin/live", json=NEW_SET).status_code == 409


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"name": "Permit Fees"}, "must match"),
        ({"key_field": "permit_name"}, "is also a field"),
        ({"fields": [{"name": "a", "type": "text"}, {"name": "a", "type": "int"}]}, "duplicate"),
        ({"fields": [{"name": "Fee", "type": "money"}]}, "field name 'Fee'"),
    ],
)
def test_bad_dataset(client: TestClient, change: dict[str, object], message: str) -> None:
    response = client.post("/admin/live", json={**NEW_SET, **change})
    assert response.status_code == 422
    assert message in response.json()["detail"]


def test_unknown_field_type(client: TestClient) -> None:
    body = {**NEW_SET, "fields": [{"name": "x", "type": "colour"}]}
    assert client.post("/admin/live", json=body).status_code == 422


def test_rows_add_edit_delete_with_history(client: TestClient) -> None:
    rows = client.get("/admin/live/trek_prices/rows").json()
    assert rows["dataset"]["rows"] == 1
    assert [(r["key"], r["values"]) for r in rows["items"]] == [
        ("abc", {"trek_name": "ABC", "price_usd": 950, "days": 10})
    ]

    added = client.put(
        "/admin/live/trek_prices/rows/ebc",
        json={"values": {"trek_name": " Everest ", "price_usd": "USD 1,350", "days": 14}},
    )
    assert added.status_code == 200, added.text
    assert added.json()["change"] == "added"
    assert added.json()["row"]["values"] == {"trek_name": "Everest", "price_usd": 1350, "days": 14}
    assert added.json()["row"]["updated_by"] == "admin"

    changed = client.put(
        "/admin/live/trek_prices/rows/ebc",
        json={"values": {"key": "ebc", "trek_name": "Everest", "price_usd": "1400", "days": ""}},
    ).json()
    assert changed["change"] == "changed"
    assert changed["row"]["values"] == {"trek_name": "Everest", "price_usd": 1400}
    same = client.put(
        "/admin/live/trek_prices/rows/ebc",
        json={"values": {"trek_name": "Everest", "price_usd": 1400}},
    ).json()
    assert same["change"] == "unchanged"

    assert client.delete("/admin/live/trek_prices/rows/ebc").status_code == 204
    assert client.delete("/admin/live/trek_prices/rows/ebc").status_code == 404

    history = client.get("/admin/live/trek_prices/history").json()["items"]
    assert [(h["key"], h["changed_by"]) for h in history] == [
        ("ebc", "admin"),
        ("ebc", "admin"),
        ("ebc", "admin"),
        ("abc", "seed"),
    ]
    assert history[0]["new_values"] is None
    assert history[1]["old_values"]["price_usd"] == 1350
    assert len(client.get("/admin/live/trek_prices/history?limit=1").json()["items"]) == 1


@pytest.mark.parametrize(
    ("key", "values", "column"),
    [
        ("ebc", {"trek_name": "Everest", "price_usd": "cheap"}, "price_usd"),
        ("ebc", {"trek_name": "Everest", "price_usd": 1, "days": 1.5}, "days"),
        ("ebc", {"trek_name": "Everest", "colour": "red"}, "colour"),
        ("EBC!", {"trek_name": "Everest"}, "key"),
    ],
)
def test_bad_row(
    client: TestClient, repos: FakeRepo, key: str, values: dict[str, object], column: str
) -> None:
    response = client.put(f"/admin/live/trek_prices/rows/{key}", json={"values": values})
    assert response.status_code == 422
    assert response.json()["column"] == column
    assert column in response.json()["detail"]
    assert list(repos.live_data.facts["trek_prices"]) == ["abc"]


def test_key_in_body_must_match_url(client: TestClient) -> None:
    response = client.put(
        "/admin/live/trek_prices/rows/ebc", json={"values": {"key": "abc", "trek_name": "X"}}
    )
    assert response.status_code == 422


def test_unknown_dataset(client: TestClient) -> None:
    for method, path in [
        ("GET", "/admin/live/nope/rows"),
        ("PUT", "/admin/live/nope/rows/abc"),
        ("DELETE", "/admin/live/nope/rows/abc"),
        ("GET", "/admin/live/nope/history"),
        ("GET", "/admin/live/nope/export"),
    ]:
        response = client.request(method, path, json={"values": {}})
        assert response.status_code == 404, (method, path)


def test_sheet_linked_rows_are_read_only(client: TestClient, repos: FakeRepo) -> None:
    link_to_sheet(repos)
    put = client.put("/admin/live/trek_prices/rows/abc", json={"values": {"price_usd": 1}})
    assert put.status_code == 409
    assert "Google Sheet" in put.json()["detail"]
    assert client.delete("/admin/live/trek_prices/rows/abc").status_code == 409
    files = {"file": ("p.csv", b"key,price_usd\nabc,1\n")}
    assert client.post("/admin/live/trek_prices/import", files=files).status_code == 409
    assert client.get("/admin/live/trek_prices/rows").status_code == 200
    assert client.get("/admin/live/trek_prices/export").status_code == 200
    assert repos.live_data.facts["trek_prices"]["abc"].values["price_usd"] == 950


def test_change_marks_groups_that_used_it_stale(client: TestClient, repos: FakeRepo) -> None:
    price = add_group_sync(repos, "How much is ABC?", ("trek_prices:abc:price_usd",))
    days = add_group_sync(repos, "How long is ABC?", ("trek_prices:abc:days",))
    client.put(
        "/admin/live/trek_prices/rows/abc",
        json={"values": {"trek_name": "ABC", "price_usd": 990, "days": 10}},
    )
    assert client.get(f"/admin/groups/{price}").json()["latest"]["stale"] is True
    assert client.get(f"/admin/groups/{days}").json()["latest"]["stale"] is False


def add_group_sync(repos: FakeRepo, question: str, facts: tuple[str, ...]) -> str:
    return str(asyncio.run(add_group(repos, question, live_facts=facts)))


CSV = b"key,trek_name,price_usd,days\nabc,ABC,950,10\nebc,Everest,$1350,14\n"


def test_import_dry_run_then_apply(client: TestClient, repos: FakeRepo) -> None:
    files = {"file": ("prices.csv", CSV)}
    preview = client.post("/admin/live/trek_prices/import?dry_run=true", files=files).json()
    assert (preview["dry_run"], preview["applied"], preview["problems"]) == (True, False, [])
    assert preview["counts"] == {"added": 1, "changed": 0, "unchanged": 1}
    assert [(r["line"], r["key"], r["change"]) for r in preview["rows"]] == [
        (2, "abc", "unchanged"),
        (3, "ebc", "added"),
    ]
    assert "ebc" not in repos.live_data.facts["trek_prices"]

    applied = client.post("/admin/live/trek_prices/import", files=files).json()
    assert applied["applied"] is True
    assert repos.live_data.facts["trek_prices"]["ebc"].values["price_usd"] == 1350
    assert repos.live_data.facts["trek_prices"]["ebc"].updated_by == "csv_import"
    history = client.get("/admin/live/trek_prices/history").json()["items"]
    assert [h["key"] for h in history] == ["ebc", "abc"]  # unchanged rows write no history


def test_import_with_problems_writes_nothing(client: TestClient, repos: FakeRepo) -> None:
    files = {"file": ("prices.csv", b"key,trek_name,price_usd\nebc,Everest,1350\nmanaslu,M,lots\n")}
    preview = client.post("/admin/live/trek_prices/import?dry_run=true", files=files)
    assert preview.status_code == 200
    assert preview.json()["problems"] == [
        {"line": 3, "column": "price_usd", "message": "'lots' is not an amount of money"}
    ]
    response = client.post("/admin/live/trek_prices/import", files=files)
    assert response.status_code == 422
    assert response.json()["applied"] is False
    assert list(repos.live_data.facts["trek_prices"]) == ["abc"]


def test_import_rejects_unreadable_files(app: FastAPI, client: TestClient) -> None:
    latin1 = {"file": ("p.csv", "key,trek_name\nabc,Café\n".encode("latin-1"))}
    assert client.post("/admin/live/trek_prices/import", files=latin1).status_code == 422
    app.state.settings = admin_settings().model_copy(update={"max_upload_mb": 1})
    big = {"file": ("p.csv", b"key\n" + b"a\n" * 600_000)}
    response = client.post("/admin/live/trek_prices/import", files=big)
    assert response.status_code == 422
    assert "MAX_UPLOAD_MB" in response.json()["detail"]


def test_export(client: TestClient) -> None:
    response = client.get("/admin/live/trek_prices/export")
    assert response.headers["content-type"].startswith("text/csv")
    assert 'filename="trek_prices.csv"' in response.headers["content-disposition"]
    assert response.text == "key,trek_name,price_usd,days\nabc,ABC,950,10\n"
    files = {"file": ("trek_prices.csv", response.content)}
    again = client.post("/admin/live/trek_prices/import?dry_run=true", files=files).json()
    assert again["counts"] == {"added": 0, "changed": 0, "unchanged": 1}


def test_needs_the_admin_token(client: TestClient) -> None:
    del client.headers["Authorization"]
    assert client.get("/admin/live").status_code == 401
    assert client.put("/admin/live/trek_prices/rows/abc", json={"values": {}}).status_code == 401
