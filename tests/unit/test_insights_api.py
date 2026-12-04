"""GET /admin/insights and PATCH /admin/groups/{id} (#31)."""

import uuid
from collections.abc import Iterator
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import create_app
from tests.admin_support import add_group, admin_client, admin_settings
from tests.fakes import FakeEmbedder, FakeRepo, FixedClock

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


async def test_insights(client: TestClient, repos: FakeRepo) -> None:
    abc = await add_group(repos, "How much is ABC?", asks=3, at=NOW - timedelta(days=2))
    old = await add_group(repos, "Old question?", asks=2, at=NOW - timedelta(days=40))
    mustang = await add_group(repos, "Mustang trek?", asks=2, at=NOW - timedelta(days=1))
    await repos.review.mark_out_of_scope(mustang, "Not offered", at=NOW)
    client.patch(f"/admin/groups/{abc}", json={"topic": "Prices"})

    body = client.get("/admin/insights?days=30").json()
    assert (body["days"], body["timezone"], body["log_retention_days"]) == (
        30,
        "Asia/Kathmandu",
        90,
    )
    assert [t["question"] for t in body["top_all_time"]] == [
        "How much is ABC?",
        "Mustang trek?",  # ties: asked more recently first
        "Old question?",
    ]
    recent = body["top_recent"]
    assert [(t["question"], t["recent"], t["trend"]) for t in recent] == [
        ("How much is ABC?", 3, "new"),
        ("Mustang trek?", 2, "new"),
    ]
    assert recent[0]["topic"] == "prices"
    old_row = body["top_all_time"][2]
    assert (old_row["group_id"], old_row["recent"], old_row["previous"]) == (str(old), 0, 2)
    assert body["unmet_demand"] == [
        {
            "group_id": str(mustang),
            "question": "Mustang trek?",
            "kind": "out_of_scope",
            "note": "Not offered",
            "ask_count": 2,
            "recent": 2,
        }
    ]
    assert body["topics"][0] == {
        "topic": "prices",
        "groups": 1,
        "questions": 3,
        "previous": 0,
        "trend": "new",
    }
    assert sum(w["questions"] for w in body["weeks"]) == 5
    assert body["weeks"][-1]["fallback_rate"] == 1.0
    assert len(body["busiest_hours"]) == 24


@pytest.mark.parametrize("days", [0, 366, -1])
def test_days_bounds(client: TestClient, days: int) -> None:
    assert client.get(f"/admin/insights?days={days}").status_code == 422


def test_insights_when_empty(client: TestClient) -> None:
    body = client.get("/admin/insights").json()
    assert body["days"] == 30
    assert (body["top_all_time"], body["topics"], body["unmet_demand"]) == ([], [], [])


async def test_edit_topic_only(client: TestClient, repos: FakeRepo) -> None:
    group_id = await add_group(repos, "How much is ABC?")
    before = list(repos.question_groups.embeddings[group_id] or [])
    out = client.patch(f"/admin/groups/{group_id}", json={"topic": "  Trek   Prices "}).json()
    assert (out["topic"], out["canonical_question"]) == ("trek prices", "How much is ABC?")
    assert repos.question_groups.embeddings[group_id] == before
    cleared = client.patch(f"/admin/groups/{group_id}", json={"topic": ""}).json()
    assert cleared["topic"] is None
    kept = client.patch(f"/admin/groups/{group_id}", json={}).json()
    assert kept["topic"] is None


async def test_edit_canonical_question_masks_and_reembeds(
    client: TestClient, repos: FakeRepo
) -> None:
    group_id = await add_group(repos, "abc price")
    out = client.patch(
        f"/admin/groups/{group_id}",
        json={"canonical_question": "  ABC price? mail me at a@b.example ", "topic": "prices"},
    ).json()
    assert out["canonical_question"] == "ABC price? mail me at [email]"
    assert out["topic"] == "prices"
    assert repos.question_groups.embeddings[group_id] == FakeEmbedder().vector(
        "ABC price? mail me at [email]"
    )


async def test_edit_refusals(client: TestClient, repos: FakeRepo, app: FastAPI) -> None:
    group_id = await add_group(repos, "abc price")
    assert client.patch(f"/admin/groups/{uuid.uuid4()}", json={"topic": "x"}).status_code == 404
    blank = client.patch(f"/admin/groups/{group_id}", json={"canonical_question": "  "})
    assert blank.status_code == 422
    long = client.patch(f"/admin/groups/{group_id}", json={"topic": "x" * 41})
    assert long.status_code == 422
    app.state.embedder = None
    no_embedder = client.patch(f"/admin/groups/{group_id}", json={"canonical_question": "New?"})
    assert no_embedder.status_code == 503
    # The topic alone doesn't need embeddings.
    assert client.patch(f"/admin/groups/{group_id}", json={"topic": "x"}).status_code == 200
