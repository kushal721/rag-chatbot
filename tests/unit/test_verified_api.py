"""Verified answers management: list, history, edit = new version, retire, re-checked (#23,
FR-14; AGENTS.md rule 6)."""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import create_app
from tests.admin_support import add_group, admin_client, admin_settings, seed_prices
from tests.fakes import FakeEmbedder, FakeRepo, FixedClock

QUESTION = "How much is the ABC trek?"
TEMPLATE = "The ABC trek costs {trek_prices.price_usd:abc|usd} per person."


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def repos() -> FakeRepo:
    return FakeRepo()


@pytest.fixture
def app() -> FastAPI:
    return create_app(admin_settings())


@pytest.fixture
def client(app: FastAPI, repos: FakeRepo, clock: FixedClock) -> Iterator[TestClient]:
    with admin_client(app, repos, clock) as c:
        yield c


async def approved(client: TestClient, repos: FakeRepo, question: str = QUESTION) -> str:
    """A verified answer made the real way: a group approved through the API."""
    if await repos.live_data.get_dataset("trek_prices") is None:
        await seed_prices(repos)
    group_id = await add_group(repos, question)
    response = client.post(
        f"/admin/groups/{group_id}/approve",
        json={"answer_template": TEMPLATE, "review_by": "2027-06-30"},
    )
    assert response.status_code == 200, response.text
    return str(response.json()["verified_answer_id"])


def edit(client: TestClient, answer_id: str, **body: Any) -> Any:
    return client.put(f"/admin/verified/{answer_id}", json={"answer_template": TEMPLATE, **body})


async def test_list_and_history_with_preview(client: TestClient, repos: FakeRepo) -> None:
    first = await approved(client, repos)
    second = await approved(client, repos, "Price of the ABC trek for one?")
    await repos.verified.flag_recheck(uuid.UUID(first), "document_updated")

    body = client.get("/admin/verified").json()
    assert (body["status"], body["total"]) == ("active", 2)
    assert [i["id"] for i in body["items"]] == [first, second]  # re-check first
    assert body["items"][0]["recheck_reason"] == "document_updated"

    detail = client.get(f"/admin/verified/{second}/history").json()
    assert detail["current"]["answer_template"] == TEMPLATE
    assert [v["version"] for v in detail["versions"]] == [1]
    assert detail["preview"]["text"].startswith("The ABC trek costs USD 950 per person (as of ")
    assert detail["preview"]["unresolved"] == []


async def test_edit_adds_a_version_and_keeps_the_old_one(
    client: TestClient, repos: FakeRepo
) -> None:
    v1 = await approved(client, repos)
    new_text = "It's {trek_prices.price_usd:abc|usd}, permits included."
    response = edit(client, v1, answer_template=f" {new_text} ")
    assert response.status_code == 200, response.text
    body = response.json()
    v2 = body["current"]["id"]
    assert v2 != v1
    assert [(v["version"], v["status"]) for v in body["versions"]] == [
        (1, "superseded"),
        (2, "active"),
    ]
    assert body["versions"][0]["answer_template"] == TEMPLATE  # never overwritten
    assert body["current"]["answer_template"] == new_text
    assert body["current"]["review_by"] == "2027-06-30"  # omitted: kept
    assert body["preview"]["text"].startswith("It's USD 950, permits included (as of")

    stored = repos.verified.answers[uuid.UUID(v2)]
    assert repos.verified.embeddings[stored.id] == repos.verified.embeddings[uuid.UUID(v1)]
    [group] = [g for g in repos.question_groups.groups.values() if g.verified_answer_id]
    assert str(group.verified_answer_id) == v2
    [case] = repos.review.eval_cases
    assert str(case.verified_answer_id) == v2

    reply = client.post("/chat", json={"session_id": str(uuid.uuid4()), "message": QUESTION}).json()
    assert reply["type"] == "verified"
    assert reply["message"].startswith("It's USD 950, permits included")


async def test_edit_review_date_and_question(client: TestClient, repos: FakeRepo) -> None:
    v1 = await approved(client, repos)
    body = edit(client, v1, review_by=None, question="What does the ABC trek cost?").json()
    assert body["current"]["review_by"] is None
    assert body["current"]["question"] == "What does the ABC trek cost?"
    new_id = uuid.UUID(body["current"]["id"])
    assert repos.verified.embeddings[new_id] == FakeEmbedder().vector(
        "What does the ABC trek cost?"
    )
    [case] = repos.review.eval_cases
    assert case.question == "What does the ABC trek cost?"


async def test_edit_updates_the_eval_case_live_checks(client: TestClient, repos: FakeRepo) -> None:
    v1 = await approved(client, repos)
    edit(
        client,
        v1,
        answer_template="{trek_prices.price_usd:abc|usd} for {trek_prices.days:abc} days.",
    )
    [case] = repos.review.eval_cases
    assert case.live_checks == [
        {"dataset": "trek_prices", "key": "abc", "field": "price_usd"},
        {"dataset": "trek_prices", "key": "abc", "field": "days"},
    ]


async def test_edit_refuses_literal_and_unknown_values(client: TestClient, repos: FakeRepo) -> None:
    v1 = await approved(client, repos)
    literal = edit(client, v1, answer_template="It costs USD 950.")
    assert literal.status_code == 422
    assert literal.json()["items"][0]["suggestion"] == "{trek_prices.price_usd:abc|usd}"
    unknown = edit(client, v1, answer_template="It costs {trek_prices.price_usd:k2|usd}.")
    assert unknown.status_code == 422
    assert unknown.json()["items"][0]["kind"] == "placeholder"
    assert len(repos.verified.answers) == 1


async def test_only_the_active_version_changes(client: TestClient, repos: FakeRepo) -> None:
    v1 = await approved(client, repos)
    assert edit(client, v1).status_code == 200
    assert edit(client, v1).status_code == 409
    assert client.post(f"/admin/verified/{v1}/retire").status_code == 409
    assert client.post(f"/admin/verified/{v1}/rechecked").status_code == 409
    missing = uuid.uuid4()
    assert edit(client, str(missing)).status_code == 404
    assert client.get(f"/admin/verified/{missing}/history").status_code == 404
    assert client.post(f"/admin/verified/{missing}/retire").status_code == 404


async def test_new_question_needs_embeddings(
    app: FastAPI, client: TestClient, repos: FakeRepo
) -> None:
    v1 = await approved(client, repos)
    app.state.embedder = None
    assert edit(client, v1, question="Something else?").status_code == 503
    assert edit(client, v1).status_code == 200  # same question: no embedding needed


async def test_retire(client: TestClient, repos: FakeRepo) -> None:
    v1 = await approved(client, repos)
    body = client.post(f"/admin/verified/{v1}/retire").json()
    assert body["current"]["status"] == "retired"
    [group] = list(repos.question_groups.groups.values())
    assert group.review_status == "needs_review"
    [case] = repos.review.eval_cases
    assert not case.active
    assert client.get("/admin/verified").json()["total"] == 0
    assert client.get("/admin/verified?status=retired").json()["total"] == 1
    assert client.post(f"/admin/verified/{v1}/retire").status_code == 409

    reply = client.post("/chat", json={"session_id": str(uuid.uuid4()), "message": QUESTION}).json()
    assert reply["type"] != "verified"


async def test_status_filter(client: TestClient, repos: FakeRepo) -> None:
    v1 = await approved(client, repos)
    edit(client, v1)
    counts = {
        s: client.get(f"/admin/verified?status={s}").json()["total"]
        for s in ("active", "superseded", "retired", "all")
    }
    assert counts == {"active": 1, "superseded": 1, "retired": 0, "all": 2}
    assert client.get("/admin/verified?status=draft").status_code == 422


async def test_rechecked(client: TestClient, repos: FakeRepo) -> None:
    v1 = await approved(client, repos)
    answer_id = uuid.UUID(v1)
    await repos.verified.flag_recheck(answer_id, "document_updated")
    body = client.post(f"/admin/verified/{v1}/rechecked").json()
    assert (body["current"]["needs_recheck"], body["current"]["recheck_reason"]) == (False, None)
    assert body["current"]["review_by"] == "2027-06-30"  # in the future: kept
    assert body["current"]["version"] == 1  # no new version for a re-check
    assert client.get("/admin/review?list=recheck").json()["total"] == 0

    explicit = client.post(f"/admin/verified/{v1}/rechecked", json={"review_by": "2027-12-31"})
    assert explicit.json()["current"]["review_by"] == "2027-12-31"


async def test_rechecked_drops_a_passed_review_date(client: TestClient, repos: FakeRepo) -> None:
    v1 = await approved(client, repos)
    edit(client, v1, review_by="2027-01-01")  # clock: 9 January 2027
    [active] = client.get("/admin/review?list=recheck").json()["items"]
    body = client.post(f"/admin/verified/{active['verified_answer_id']}/rechecked").json()
    assert body["current"]["review_by"] is None
    assert client.get("/admin/review?list=recheck").json()["total"] == 0


async def test_rechecked_refuses_unfillable_answers(client: TestClient, repos: FakeRepo) -> None:
    v1 = await approved(client, repos)
    await repos.live_data.delete_fact("trek_prices", "abc", "test")
    await repos.verified.flag_recheck(uuid.UUID(v1), "missing_live_field")
    response = client.post(f"/admin/verified/{v1}/rechecked")
    assert response.status_code == 422
    assert response.json()["items"] == ["{trek_prices.price_usd:abc|usd}"]
    assert repos.verified.answers[uuid.UUID(v1)].needs_recheck
    preview = client.get(f"/admin/verified/{v1}/history").json()["preview"]
    assert preview["unresolved"] == ["{trek_prices.price_usd:abc|usd}"]


async def test_needs_the_admin_token(client: TestClient, repos: FakeRepo) -> None:
    v1 = await approved(client, repos)
    del client.headers["Authorization"]
    assert client.get("/admin/verified").status_code == 401
    assert client.put(f"/admin/verified/{v1}", json={"answer_template": "x"}).status_code == 401
    assert client.post(f"/admin/verified/{v1}/retire").status_code == 401
    assert repos.verified.answers[uuid.UUID(v1)].status == "active"


@pytest.mark.parametrize("body", [{}, {"answer_template": ""}, {"answer_template": "x" * 4001}])
async def test_edit_validation(client: TestClient, repos: FakeRepo, body: dict[str, Any]) -> None:
    v1 = await approved(client, repos)
    assert client.put(f"/admin/verified/{v1}", json=body).status_code == 422
