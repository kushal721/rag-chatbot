"""GET /admin/reports/live (#30): range, last N, defaults, validation and export."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import create_app
from app.repo.question_log import NewLogEntry
from tests.admin_support import add_group, admin_client, admin_settings, seed_prices
from tests.fakes import FakeRepo, FixedClock

NOW = FixedClock().now()  # 2027-01-09 10:00 Kathmandu


@pytest.fixture
def repos() -> FakeRepo:
    return FakeRepo()


@pytest.fixture
def app() -> FastAPI:
    return create_app(admin_settings())


@pytest.fixture
def client(app: FastAPI, repos: FakeRepo) -> Iterator[TestClient]:
    with admin_client(app, repos, FixedClock()) as c:
        yield c


async def ask(repos: FakeRepo, at: datetime, outcome: str = "answered", latency: int = 50) -> None:
    await repos.question_log.insert(
        NewLogEntry(
            public_id=uuid.uuid4(),
            created_at=at,
            session_id="s9",
            client_hash="c",
            question_masked="Q?",
            outcome=outcome,
            llm_confidence=100,
            final_confidence=100,
            checks=None,
            draft_answer="A",
            answer_shown="A",
            sources=[],
            live_facts_used=[],
            fallback_reason=None,
            model="fake:fake",
            latency_ms=latency,
        )
    )


async def test_date_range(client: TestClient, repos: FakeRepo) -> None:
    await seed_prices(repos)
    group = await add_group(repos, "How much is ABC?", asks=2, at=NOW - timedelta(days=1))
    await ask(repos, NOW - timedelta(days=5))  # before the range
    await repos.review.mark_out_of_scope(group, None, at=NOW)

    body = client.get("/admin/reports/live?from=2027-01-07&to=2027-01-09").json()
    assert body["timezone"] == "Asia/Kathmandu"
    assert body["period"]["kind"] == "range"
    assert (body["period"]["from_day"], body["period"]["to_day"]) == ("2027-01-07", "2027-01-09")
    assert body["volume"]["questions"] == 2
    assert [d["questions"] for d in body["volume"]["per_day"]] == [0, 2, 0]
    assert body["outcomes"][3] == {"name": "fallback", "count": 2, "rate": 1.0}
    assert body["confidence"]["lowered"] == 2
    assert body["review"]["out_of_scope"] == 1
    [top] = body["top_asked"]
    assert (top["group_id"], top["question"], top["asked"]) == (str(group), "How much is ABC?", 2)
    assert body["freshness"]["stale_days"] == 14
    assert body["latency"][-1] == {"outcome": "all", "count": 2, "p50_ms": 5, "p95_ms": 5}


async def test_default_is_the_last_30_days(client: TestClient, repos: FakeRepo) -> None:
    await ask(repos, NOW - timedelta(days=29, hours=10))  # 2026-12-11, the first day
    await ask(repos, NOW - timedelta(days=31))
    body = client.get("/admin/reports/live").json()
    assert (body["period"]["from_day"], body["period"]["to_day"]) == ("2026-12-11", "2027-01-09")
    assert len(body["volume"]["per_day"]) == 30
    assert body["volume"]["questions"] == 1


async def test_last_n(client: TestClient, repos: FakeRepo) -> None:
    for i in range(4):
        await ask(repos, NOW - timedelta(days=10 - i), latency=i)
    body = client.get("/admin/reports/live?last_n=3").json()
    assert (body["period"]["kind"], body["period"]["last_n"]) == ("last_n", 3)
    assert body["volume"]["questions"] == 3
    assert body["period"]["start"] == (NOW - timedelta(days=9)).isoformat()
    assert body["latency"][0] == {"outcome": "answered", "count": 3, "p50_ms": 2, "p95_ms": 3}


@pytest.mark.parametrize(
    "query",
    [
        "from=2027-01-01",
        "to=2027-01-01",
        "from=2027-01-02&to=2027-01-01",
        "from=2026-01-01&to=2027-01-02",  # 367 days
        "from=2027-01-01&to=2027-01-02&last_n=5",
        "last_n=0",
        "last_n=10001",
        "from=yesterday&to=2027-01-01",
        "format=pdf",
    ],
)
def test_bad_queries(client: TestClient, query: str) -> None:
    response = client.get(f"/admin/reports/live?{query}")
    assert response.status_code == 422, query


def test_a_full_year_is_fine(client: TestClient) -> None:
    assert client.get("/admin/reports/live?from=2026-01-09&to=2027-01-09").status_code == 200


async def test_markdown_export(client: TestClient, repos: FakeRepo) -> None:
    await add_group(repos, "Is K2 open?", at=NOW - timedelta(hours=1))
    response = client.get("/admin/reports/live?from=2027-01-09&to=2027-01-09&format=md")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/markdown; charset=utf-8"
    assert response.headers["content-disposition"] == (
        'attachment; filename="live-report-2027-01-09-to-2027-01-09.md"'
    )
    assert response.text.startswith("# Live report — 2027-01-09 to 2027-01-09")
    assert "| Is K2 open? | 1 |" in response.text


async def test_csv_export_of_last_n(client: TestClient, repos: FakeRepo) -> None:
    await ask(repos, datetime(2027, 1, 9, 1, 0, tzinfo=UTC))
    response = client.get("/admin/reports/live?last_n=100&format=csv")
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert response.headers["content-disposition"] == (
        'attachment; filename="live-report-last-100-2027-01-09.csv"'
    )
    lines = response.text.splitlines()
    assert lines[0] == "section,metric,value"
    assert "volume,questions,1" in lines


def test_needs_the_token(app: FastAPI, repos: FakeRepo) -> None:
    with admin_client(app, repos, FixedClock()) as c:
        del c.headers["Authorization"]
        assert c.get("/admin/reports/live").status_code == 401
