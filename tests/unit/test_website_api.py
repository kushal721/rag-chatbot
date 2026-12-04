"""GET/PUT /admin/website, POST /admin/website/crawl and POST /internal/crawl (#86)."""

import asyncio
from collections.abc import Iterator

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.main import create_app
from tests.admin_support import admin_client, admin_settings
from tests.fakes import FakeRepo, FixedClock

CRON = "test-cron-secret"
SITE = "https://site.example"
PAGE = (
    "<html><head><title>Home</title></head><body><main><h1>Home</h1>"
    "<p>We run guided treks in Nepal from Kathmandu.</p></main></body></html>"
)


@pytest.fixture
def repos() -> FakeRepo:
    return FakeRepo()


@pytest.fixture
def app() -> FastAPI:
    settings = admin_settings().model_copy(
        update={
            "cron_secret": SecretStr(CRON),
            "crawl_allow_private_hosts": True,  # the fake site needs no DNS
            "crawl_max_pages": 7,
        }
    )
    return create_app(settings)


@pytest.fixture
def client(app: FastAPI, repos: FakeRepo) -> Iterator[TestClient]:
    with admin_client(app, repos, FixedClock()) as c:
        yield c


@pytest.fixture
def site() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=SITE, assert_all_called=False) as mock:
        mock.get("/robots.txt").respond(404)
        mock.get("/sitemap.xml").respond(404)
        mock.get("/").respond(200, text=PAGE, headers={"content-type": "text/html"})
        yield mock


def test_settings_start_empty_and_are_validated(client: TestClient) -> None:
    assert client.get("/admin/website").json() == {
        "address": None,
        "excluded": [],
        "max_pages": 7,
        "last_crawl": None,
    }
    body = client.put(
        "/admin/website", json={"address": "site.example", "excluded": ["finance", ""]}
    ).json()
    assert (body["address"], body["excluded"]) == ("https://site.example/", ["/finance"])
    bad = client.put("/admin/website", json={"address": "ftp://site.example", "excluded": []})
    assert bad.status_code == 422
    assert "http://" in bad.json()["detail"]
    assert client.get("/admin/website").json()["address"] == "https://site.example/"
    too_many = client.put("/admin/website", json={"address": None, "excluded": ["/x"] * 101})
    assert too_many.status_code == 422


def test_crawl_needs_an_address(client: TestClient) -> None:
    response = client.post("/admin/website/crawl")
    assert response.status_code == 422
    assert response.json()["detail"] == "Set the website address first."


def test_crawl_now(client: TestClient, repos: FakeRepo, site: respx.MockRouter) -> None:
    client.put("/admin/website", json={"address": SITE, "excluded": []})
    summary = client.post("/admin/website/crawl").json()
    assert summary["pages"] == [
        {"url": f"{SITE}/", "slug": "web-home", "title": "Home", "outcome": "created"}
    ]
    assert client.get("/admin/website").json()["last_crawl"] == summary
    docs = client.get("/admin/documents").json()["items"]
    assert [d["slug"] for d in docs] == ["web-home"]


def test_crawl_needs_embeddings(app: FastAPI, client: TestClient) -> None:
    client.put("/admin/website", json={"address": SITE, "excluded": []})
    app.state.embedder = None
    assert client.post("/admin/website/crawl").status_code == 503


def test_one_crawl_at_a_time(app: FastAPI, client: TestClient) -> None:
    client.put("/admin/website", json={"address": SITE, "excluded": []})
    lock = asyncio.Lock()
    app.state.crawl_lock = lock

    async def hold() -> None:
        await lock.acquire()

    asyncio.run(hold())
    response = client.post("/admin/website/crawl")
    assert (response.status_code, response.json()["detail"]) == (409, "A crawl is already running.")


def test_signed_out_and_public_read(repos: FakeRepo) -> None:
    settings = admin_settings().model_copy(update={"admin_public_read": True})
    with admin_client(create_app(settings), repos, FixedClock()) as c:
        del c.headers["Authorization"]
        assert c.get("/admin/website").status_code == 200
        assert c.put("/admin/website", json={"address": SITE}).status_code == 401
        assert c.post("/admin/website/crawl").status_code == 401


def test_daily_job(client: TestClient, site: respx.MockRouter) -> None:
    cron = {"Authorization": f"Bearer {CRON}"}
    assert client.post("/internal/crawl").status_code == 401  # the admin token isn't enough
    assert client.post("/internal/crawl", headers=cron).json() == {"skipped": "no website set"}
    client.put("/admin/website", json={"address": SITE, "excluded": []})
    body = client.post("/internal/crawl", headers=cron).json()
    assert [p["slug"] for p in body["pages"]] == ["web-home"]


def test_crawl_of_an_unreachable_site(client: TestClient) -> None:
    client.put("/admin/website", json={"address": SITE, "excluded": []})
    with respx.mock(base_url=SITE) as mock:
        mock.get(url__regex=".*").mock(side_effect=httpx.ConnectError("down"))
        summary = client.post("/admin/website/crawl").json()
    assert summary["pages"] == []
    assert summary["skipped"] == [{"url": f"{SITE}/", "reason": "couldn't load (ConnectError)"}]
