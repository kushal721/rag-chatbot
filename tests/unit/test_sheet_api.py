"""Google Sheet link, sync now, unlink, sync log (#26) and POST /internal/sync-sheets."""

import asyncio
import base64
import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.livedata.sheets import SheetReadError
from app.main import _service_account, create_app
from tests.admin_support import add_group, admin_client, admin_settings, seed_prices
from tests.fakes import FakeRepo, FakeSheets, FixedClock

SHEET_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
URL = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit#gid=0"
ROWS: list[list[Any]] = [
    ["key", "trek_name", "price_usd", "days", "Notes"],
    ["abc", "ABC", 990, 10, "price up"],
    ["ebc", "EBC", 1350, 14],
    ["poon", "Poon Hill", "cheap", 5],
]
LINK = {"sheet_url": URL, "sheet_range": "Prices!A1:E20"}
CRON = "cron-secret-for-tests"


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
def sheets() -> FakeSheets:
    sheets = FakeSheets()
    sheets.sheets[SHEET_ID] = ROWS
    return sheets


@pytest.fixture
def app() -> FastAPI:
    return create_app(admin_settings().model_copy(update={"cron_secret": SecretStr(CRON)}))


@pytest.fixture
def client(
    app: FastAPI, repos: FakeRepo, clock: FixedClock, sheets: FakeSheets
) -> Iterator[TestClient]:
    with admin_client(app, repos, clock) as c:
        app.state.sheets = sheets
        yield c


def test_test_sync_writes_nothing(client: TestClient, repos: FakeRepo) -> None:
    response = client.post("/admin/live/trek_prices/sheet?dry_run=true", json=LINK)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["header"] == ["key", "trek_name", "price_usd", "days", "Notes"]
    assert body["column_map"] == {  # columns named like the data set's, by default
        "key": "key",
        "trek_name": "trek_name",
        "price_usd": "price_usd",
        "days": "days",
    }
    assert body["counts"] == {"added": 1, "changed": 1, "unchanged": 0, "removed": 0}
    assert body["error"] is None
    assert body["problems"] == [
        {"row": 4, "column": "price_usd", "message": "'cheap' is not an amount of money"}
    ]
    assert repos.live_data.datasets["trek_prices"].source == "manual"
    assert repos.live_data.facts["trek_prices"]["abc"].values["price_usd"] == 950


def test_link_runs_the_first_sync(client: TestClient, repos: FakeRepo, sheets: FakeSheets) -> None:
    stale = _group(repos, ("trek_prices:abc:price_usd",))
    body = client.post("/admin/live/trek_prices/sheet", json=LINK).json()
    assert body["dataset"]["source"] == "sheet"
    assert body["dataset"]["sheet"] == {
        "sheet_url": f"https://docs.google.com/spreadsheets/d/{SHEET_ID}",
        "sheet_range": "Prices!A1:E20",
        "column_map": {
            "key": "key",
            "trek_name": "trek_name",
            "price_usd": "price_usd",
            "days": "days",
        },
    }
    assert body["dataset"]["last_sync_status"] == "partial"
    assert (body["sync"]["status"], body["sync"]["added"], body["sync"]["changed"]) == (
        "partial",
        1,
        1,
    )
    assert repos.live_data.facts["trek_prices"]["abc"].values["price_usd"] == 990
    assert repos.live_data.facts["trek_prices"]["abc"].updated_by == "sheet_sync"
    assert client.get(f"/admin/groups/{stale}").json()["latest"]["stale"] is True  # FR-17
    # Linked rows are read-only here.
    put = client.put("/admin/live/trek_prices/rows/abc", json={"values": {"price_usd": 1}})
    assert put.status_code == 409
    listed = client.get("/admin/live").json()
    assert listed["service_account_email"] == sheets.email


def _group(repos: FakeRepo, facts: tuple[str, ...]) -> str:
    return str(asyncio.run(add_group(repos, "How much is ABC?", live_facts=facts)))


def test_explicit_column_map(client: TestClient, sheets: FakeSheets) -> None:
    sheets.sheets[SHEET_ID] = [["Trek", "Name", "Price"], ["abc", "ABC", 999]]
    column_map = {"Trek": "key", "Name": "trek_name", "Price": "price_usd"}
    body = client.post(
        "/admin/live/trek_prices/sheet?dry_run=true", json={**LINK, "column_map": column_map}
    ).json()
    assert (body["column_map"], body["counts"]["changed"]) == (column_map, 1)


@pytest.mark.parametrize(
    ("link", "message"),
    [
        ({**LINK, "sheet_url": "https://example.com/x"}, "docs.google.com"),
        ({**LINK, "sheet_range": "A!B!C"}, "isn't a range"),
        ({**LINK, "sheet_url": "https://docs.google.com/spreadsheets/d/" + "Z" * 30}, "No sheet"),
    ],
)
def test_unusable_links_are_refused(
    client: TestClient, repos: FakeRepo, link: dict[str, Any], message: str
) -> None:
    for dry_run in ("true", "false"):
        response = client.post(f"/admin/live/trek_prices/sheet?dry_run={dry_run}", json=link)
        assert response.status_code == 422
        assert message in response.json()["detail"]
    assert repos.live_data.datasets["trek_prices"].source == "manual"


@pytest.mark.parametrize(
    ("column_map", "message"),
    [
        ({"trek_name": "trek_name"}, "Map a sheet column to key"),
        ({"Trek": "key", "price_usd": "price_usd"}, "'Trek' isn't in the sheet's first row"),
    ],
)
def test_map_problems_return_the_header_to_fix_it(
    client: TestClient, repos: FakeRepo, column_map: dict[str, str], message: str
) -> None:
    body = {**LINK, "column_map": column_map}
    preview = client.post("/admin/live/trek_prices/sheet?dry_run=true", json=body)
    assert preview.status_code == 200
    assert message in preview.json()["error"]
    assert preview.json()["header"] == ["key", "trek_name", "price_usd", "days", "Notes"]
    link = client.post("/admin/live/trek_prices/sheet", json=body)
    assert link.status_code == 422
    assert message in link.json()["detail"]
    assert repos.live_data.datasets["trek_prices"].source == "manual"


def test_unreadable_sheet_is_refused(client: TestClient, sheets: FakeSheets) -> None:
    sheets.sheets[SHEET_ID] = SheetReadError("The sheet isn't shared with sync@…")
    response = client.post("/admin/live/trek_prices/sheet", json=LINK)
    assert (response.status_code, response.json()["detail"]) == (
        422,
        "The sheet isn't shared with sync@…",
    )


def test_sync_now_log_and_unlink(client: TestClient, repos: FakeRepo, sheets: FakeSheets) -> None:
    assert client.post("/admin/live/trek_prices/sheet/sync").status_code == 409  # not linked
    assert client.delete("/admin/live/trek_prices/sheet").status_code == 409
    client.post("/admin/live/trek_prices/sheet", json=LINK)

    sheets.sheets[SHEET_ID] = [ROWS[0], ROWS[1]]  # ebc removed from the sheet; poon too
    now = client.post("/admin/live/trek_prices/sheet/sync").json()
    assert (now["status"], now["removed"], now["unchanged"]) == ("ok", 1, 1)
    assert sorted(repos.live_data.facts["trek_prices"]) == ["abc"]

    sheets.sheets[SHEET_ID] = SheetReadError("Can't reach Google Sheets (ConnectError).")
    failed = client.post("/admin/live/trek_prices/sheet/sync").json()
    assert failed["status"] == "failed"
    assert sorted(repos.live_data.facts["trek_prices"]) == ["abc"]  # last good data kept

    log = client.get("/admin/live/trek_prices/sync-log").json()["items"]
    assert [r["status"] for r in log] == ["failed", "ok", "partial"]
    assert log[0]["errors"] == [
        {"row": None, "column": None, "message": "Can't reach Google Sheets (ConnectError)."}
    ]
    assert log[2]["errors"][0]["row"] == 4
    assert len(client.get("/admin/live/trek_prices/sync-log?limit=1").json()["items"]) == 1
    assert client.get("/admin/live/nope/sync-log").status_code == 404

    unlinked = client.delete("/admin/live/trek_prices/sheet").json()
    assert (unlinked["source"], unlinked["sheet"], unlinked["rows"]) == ("manual", None, 1)
    put = client.put(
        "/admin/live/trek_prices/rows/abc",
        json={"values": {"trek_name": "ABC", "price_usd": 1000}},
    )
    assert put.status_code == 200


def test_unknown_dataset(client: TestClient) -> None:
    assert client.post("/admin/live/nope/sheet", json=LINK).status_code == 404
    assert client.post("/admin/live/nope/sheet/sync").status_code == 404
    assert client.delete("/admin/live/nope/sheet").status_code == 404


# --- /internal/sync-sheets ----------------------------------------------------------------------


def test_cron_sync_runs_every_linked_dataset(
    client: TestClient, repos: FakeRepo, sheets: FakeSheets
) -> None:
    client.post("/admin/live/trek_prices/sheet", json=LINK)
    sheets.sheets[SHEET_ID] = [ROWS[0], ["abc", "ABC", 1010, 10]]
    del client.headers["Authorization"]
    assert client.post("/internal/sync-sheets").status_code == 401
    bad = client.post("/internal/sync-sheets", headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401
    response = client.post("/internal/sync-sheets", headers={"Authorization": f"Bearer {CRON}"})
    assert response.status_code == 200
    assert response.json() == {
        "datasets": [
            {
                "name": "trek_prices",
                "status": "ok",
                "added": 0,
                "changed": 1,
                "removed": 1,
                "skipped": 0,
            }
        ],
        "ok": 1,
        "partial": 0,
        "failed": 0,
    }
    assert repos.live_data.facts["trek_prices"]["abc"].values["price_usd"] == 1010


def test_cron_sync_keeps_going_after_an_error(
    client: TestClient, repos: FakeRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.post("/admin/live/trek_prices/sheet", json=LINK)

    async def broken(dataset: str) -> int:
        raise RuntimeError("database went away")

    monkeypatch.setattr(repos.live_data, "start_sync", broken)
    response = client.post("/internal/sync-sheets", headers={"Authorization": f"Bearer {CRON}"})
    assert response.json()["failed"] == 1


def test_cron_needs_the_secret_configured(repos: FakeRepo, clock: FixedClock) -> None:
    with admin_client(create_app(admin_settings()), repos, clock) as c:
        response = c.post("/internal/sync-sheets", headers={"Authorization": f"Bearer {CRON}"})
    assert response.status_code == 503


# --- Service account setting --------------------------------------------------------------------


def test_service_account_setting(caplog: pytest.LogCaptureFixture) -> None:
    info = {"client_email": "a@b", "private_key": "secret-key-material"}
    text = json.dumps(info)
    settings = admin_settings()
    assert _service_account(settings) is None
    assert (
        _service_account(
            settings.model_copy(update={"google_service_account_json": SecretStr(text)})
        )
        == info
    )
    encoded = SecretStr(base64.b64encode(text.encode()).decode())
    assert (
        _service_account(settings.model_copy(update={"google_service_account_json_b64": encoded}))
        == info
    )
    broken = settings.model_copy(update={"google_service_account_json": SecretStr("{not json")})
    assert _service_account(broken) is None
    assert "isn't usable" in caplog.text
    assert "not json" not in caplog.text  # the key itself is never logged
