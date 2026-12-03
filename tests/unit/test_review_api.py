"""Review queue and actions: GET /admin/review, GET /admin/groups/{id}, approve, out of scope,
docs missing (#22; FR-10, FR-11; docs/answer-pipeline.md sections 4 and 6)."""

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import admin
from app.auth import issue_token
from app.config import Settings
from app.main import create_app
from app.repo.live_data import DatasetDef, FieldDef
from app.repo.question_groups import LatestAnswer, ReviewStatus
from app.repo.question_log import NewLogEntry
from app.repo.verified import NewVerifiedAnswer
from tests.fakes import FakeEmbedder, FakeLLM, FakeRepo, FixedClock

SECRET = "test-admin-token-secret"
PRICES = DatasetDef(
    name="trek_prices",
    title="Trek prices",
    key_field="key",
    fields=(
        FieldDef("trek_name", "text"),
        FieldDef("price_usd", "money", unit="USD"),
        FieldDef("days", "int", unit="days"),
    ),
)
T0 = datetime(2027, 1, 8, 6, 0, tzinfo=UTC)
CHECKS = {
    "llm_reason": "The price is in D1.",
    "results": [
        {"name": "SC-1", "passed": True, "cap": None, "detail": None},
        {"name": "SC-3", "passed": False, "cap": 40, "detail": "USD 900 not in live data"},
    ],
}


def settings() -> Settings:
    return Settings(
        _env_file=None,
        admin_password="pw",
        admin_token_secret=SECRET,
        retrieval_min_similarity=0.3,
    )


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def repos() -> FakeRepo:
    return FakeRepo()


@pytest.fixture
def app() -> FastAPI:
    return create_app(settings())


@pytest.fixture
def client(app: FastAPI, repos: FakeRepo, clock: FixedClock) -> Iterator[TestClient]:
    with TestClient(app) as c:
        app.state.repos = repos
        app.state.clock = clock
        app.state.embedder = FakeEmbedder()
        app.state.llm = FakeLLM()
        c.headers["Authorization"] = f"Bearer {issue_token(SECRET, clock.now(), 1).token}"
        yield c


async def seed_prices(repos: FakeRepo) -> None:
    await repos.live_data.create_dataset(PRICES)
    await repos.live_data.upsert_fact(
        "trek_prices", "abc", {"trek_name": "ABC", "price_usd": 950, "days": 10}, "seed"
    )


async def add_group(
    repos: FakeRepo,
    question: str,
    *,
    asks: int = 1,
    confidence: int = 40,
    draft: str | None = "The ABC trek costs USD 950 per person [D1].",
    outcome: str = "fallback",
    live_facts: tuple[str, ...] = ("trek_prices:abc:price_usd",),
    status: ReviewStatus = "needs_review",
    at: datetime = T0,
    thumbs_down: bool = False,
) -> uuid.UUID:
    """A group whose latest log row has the draft, with `asks` questions logged."""
    group_id: uuid.UUID | None = None
    for i in range(asks):
        asked_at = at + timedelta(minutes=i)
        log_id = await repos.question_log.insert(
            NewLogEntry(
                public_id=uuid.uuid4(),
                created_at=asked_at,
                session_id="s",
                client_hash="c",
                question_masked=f"{question} (#{i + 1}) [email]",
                outcome=outcome,
                llm_confidence=100,
                final_confidence=confidence,
                checks=CHECKS,
                draft_answer=draft,
                answer_shown=None,
                sources=[{"id": "D1", "kind": "document", "title": "Booking policy"}],
                live_facts_used=live_facts,
                fallback_reason="low_confidence" if confidence < 100 else None,
                model="fake:fake",
                latency_ms=5,
            )
        )
        latest = LatestAnswer(log_id, asked_at, draft, confidence, outcome)
        if group_id is None:
            group_id = await repos.question_groups.create(
                question, FakeEmbedder().vector(question), latest, status
            )
        else:
            await repos.question_groups.record_ask(
                group_id, latest, seen_status=status, new_status=status
            )
        await repos.question_log.set_group(log_id, group_id)
    assert group_id is not None
    if thumbs_down:
        await repos.question_groups.flag_thumbs_down(group_id)
    return group_id


# --- Lists ---------------------------------------------------------------------------------


async def test_unanswered_most_asked_first(client: TestClient, repos: FakeRepo) -> None:
    few = await add_group(repos, "Wifi on the ABC route?", asks=2)
    many = await add_group(repos, "How much is the ABC trek?", asks=5)
    await add_group(repos, "Best month for EBC?", asks=9, confidence=100, outcome="answered")
    await add_group(repos, "K2 treks?", asks=7, status="out_of_scope")
    await add_group(repos, "ABC days?", asks=8, status="approved")

    body = client.get("/admin/review").json()
    assert body["list"] == "unanswered" and body["total"] == 2
    assert [i["id"] for i in body["items"]] == [str(many), str(few)]
    first = body["items"][0]
    assert first["ask_count"] == 5
    assert first["latest_confidence"] == 40
    assert first["fallback_reason"] == "low_confidence"


async def test_pages(client: TestClient, repos: FakeRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(admin, "PAGE_SIZE", 2)
    for n in range(1, 6):
        await add_group(repos, f"Question {n}?", asks=n)
    pages = [client.get(f"/admin/review?page={p}").json() for p in (1, 2, 3, 4)]
    assert [len(p["items"]) for p in pages] == [2, 2, 1, 0]
    assert {p["total"] for p in pages} == {5}
    assert pages[0]["items"][0]["canonical_question"] == "Question 5?"


async def test_thumbs_down_newest_first(client: TestClient, repos: FakeRepo) -> None:
    old = await add_group(repos, "Old?", asks=9, at=T0, thumbs_down=True)
    new = await add_group(repos, "New?", asks=1, at=T0 + timedelta(hours=3), thumbs_down=True)
    await add_group(repos, "Not flagged?", asks=3)
    body = client.get("/admin/review?list=thumbs_down").json()
    assert [i["id"] for i in body["items"]] == [str(new), str(old)]
    assert body["items"][0]["flags"] == ["thumbs_down"]


async def test_recheck_lists_flagged_and_overdue_answers(
    client: TestClient, repos: FakeRepo
) -> None:
    def answer(q: str, review_by: date | None = None) -> NewVerifiedAnswer:
        return NewVerifiedAnswer(q, "Text.", [1.0, 0.0], review_by=review_by)

    flagged = await repos.verified.create(answer("Flagged?"))
    await repos.verified.flag_recheck(flagged.id, "missing_live_field")
    overdue = await repos.verified.create(answer("Overdue?", date(2027, 1, 8)))
    await repos.verified.create(answer("Due today?", date(2027, 1, 9)))  # clock: 9 Jan
    old = await repos.verified.create(answer("Old version?", date(2026, 1, 1)))
    await repos.verified.new_version(old.id, answer("New version?", date(2028, 1, 1)))

    body = client.get("/admin/review?list=recheck").json()
    assert [(i["question"], i["reason"]) for i in body["items"]] == [
        ("Flagged?", "missing_live_field"),
        ("Overdue?", "review_by passed"),
    ]
    assert body["items"][1]["verified_answer_id"] == str(overdue.id)


@pytest.mark.parametrize("query", ["list=other", "page=0", "page=x"])
def test_bad_list_query(client: TestClient, query: str) -> None:
    assert client.get(f"/admin/review?{query}").status_code == 422


# --- Group detail ----------------------------------------------------------------------------


async def test_group_detail(client: TestClient, repos: FakeRepo) -> None:
    group_id = await add_group(repos, "How much is the ABC trek?", asks=3)
    body = client.get(f"/admin/groups/{group_id}").json()
    assert body["ask_count"] == 3
    latest = body["latest"]
    assert latest["answer"] == "The ABC trek costs USD 950 per person [D1]."
    assert (latest["llm_confidence"], latest["confidence"]) == (100, 40)
    assert latest["reason"] == "The price is in D1."
    assert [c["name"] for c in latest["checks"]] == ["SC-1", "SC-3"]
    assert latest["checks"][1]["cap"] == 40
    assert latest["sources"][0]["title"] == "Booking policy"
    assert latest["live_facts_used"] == ["trek_prices:abc:price_usd"]
    questions = [q["question"] for q in body["recent_questions"]]
    assert questions[0] == "How much is the ABC trek? (#3) [email]"  # newest first, masked
    assert len(questions) == 3


async def test_recent_questions_are_capped(
    client: TestClient, repos: FakeRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(admin, "RECENT_QUESTIONS", 2)
    group_id = await add_group(repos, "Q?", asks=4)
    assert len(client.get(f"/admin/groups/{group_id}").json()["recent_questions"]) == 2


def test_unknown_group(client: TestClient) -> None:
    assert client.get(f"/admin/groups/{uuid.uuid4()}").status_code == 404
    assert client.get("/admin/groups/not-a-uuid").status_code == 422


# --- Approve ---------------------------------------------------------------------------------


async def test_approve_draft_converts_live_values(client: TestClient, repos: FakeRepo) -> None:
    await seed_prices(repos)
    group_id = await add_group(repos, "How much is the ABC trek?", thumbs_down=True)

    response = client.post(f"/admin/groups/{group_id}/approve", json={"review_by": "2027-06-30"})
    assert response.status_code == 200, response.text
    body = response.json()
    template = "The ABC trek costs {trek_prices.price_usd:abc|usd} per person."
    assert body["answer_template"] == template
    assert body["version"] == 1
    assert body["converted"] == [
        {"literal": "USD 950", "placeholder": "{trek_prices.price_usd:abc|usd}"}
    ]

    stored = repos.verified.answers[uuid.UUID(body["verified_answer_id"])]
    assert (stored.version, stored.status, stored.group_id) == (1, "active", group_id)
    assert stored.review_by == date(2027, 6, 30)
    assert stored.approved_by == "admin"
    assert repos.verified.embeddings[stored.id] == FakeEmbedder().vector(
        "How much is the ABC trek?"
    )
    group = repos.question_groups.groups[group_id]
    assert group.review_status == "approved"
    assert group.verified_answer_id == stored.id
    assert group.flags == ()
    [(case, verified_id)] = repos.review.eval_cases
    assert verified_id == stored.id
    assert case.question == "How much is the ABC trek?"
    assert (case.category, case.expected_outcome) == ("verified", "answer")
    assert list(case.live_checks) == [
        {"dataset": "trek_prices", "key": "abc", "field": "price_usd"}
    ]
    assert client.get("/admin/review").json()["total"] == 0


async def test_after_approval_the_same_question_gets_the_verified_answer(
    client: TestClient, repos: FakeRepo
) -> None:
    await seed_prices(repos)
    question = "How much is the ABC trek?"
    group_id = await add_group(repos, question)
    assert client.post(f"/admin/groups/{group_id}/approve", json={}).status_code == 200

    response = client.post("/chat", json={"session_id": str(uuid.uuid4()), "message": question})
    reply = response.json()
    assert response.status_code == 200, reply
    assert reply["type"] == "verified"
    assert reply["message"].startswith("The ABC trek costs USD 950 per person")


async def test_edited_text_is_saved_as_written(client: TestClient, repos: FakeRepo) -> None:
    await seed_prices(repos)
    group_id = await add_group(repos, "How much is the ABC trek?")
    text = "It's {trek_prices.price_usd:abc|usd}, with a licensed guide. Max altitude 4,130 m."
    body = client.post(
        f"/admin/groups/{group_id}/approve", json={"answer_template": f"  {text} "}
    ).json()
    assert body["answer_template"] == text
    assert body["converted"] == []


async def test_literal_live_values_are_refused(client: TestClient, repos: FakeRepo) -> None:
    await seed_prices(repos)
    group_id = await add_group(repos, "How much is the ABC trek?")
    response = client.post(
        f"/admin/groups/{group_id}/approve",
        json={"answer_template": "It costs USD 950 or USD 900 and takes 10 days."},
    )
    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "literal_live_values"
    items = {i["text"]: i for i in body["items"]}
    assert items["USD 950"]["suggestion"] == "{trek_prices.price_usd:abc|usd}"
    assert items["USD 950"]["kind"] == "money"
    assert items["USD 900"]["suggestion"] is None  # not a current live value
    assert items["10"]["suggestion"] == "{trek_prices.days:abc}"  # days:abc = 10
    assert repos.verified.answers == {}
    assert repos.question_groups.groups[group_id].review_status == "needs_review"


async def test_unresolved_placeholder_is_refused(client: TestClient, repos: FakeRepo) -> None:
    await seed_prices(repos)
    group_id = await add_group(repos, "How much is the EBC trek?")
    response = client.post(
        f"/admin/groups/{group_id}/approve",
        json={"answer_template": "It costs {trek_prices.price_usd:ebc|usd}."},
    )
    assert response.status_code == 422
    [item] = response.json()["items"]
    assert item["kind"] == "placeholder"


async def test_approve_needs_text(client: TestClient, repos: FakeRepo) -> None:
    group_id = await add_group(repos, "Drone at EBC?", draft=None, live_facts=())
    for payload in ({}, {"answer_template": "   "}):
        response = client.post(f"/admin/groups/{group_id}/approve", json=payload)
        assert response.status_code == 422
        assert "write the answer" in response.json()["detail"]


async def test_approve_twice_is_a_conflict(client: TestClient, repos: FakeRepo) -> None:
    await seed_prices(repos)
    group_id = await add_group(repos, "How much is the ABC trek?")
    assert client.post(f"/admin/groups/{group_id}/approve", json={}).status_code == 200
    assert client.post(f"/admin/groups/{group_id}/approve", json={}).status_code == 409
    assert len(repos.verified.answers) == 1


def test_approve_unknown_group(client: TestClient) -> None:
    assert client.post(f"/admin/groups/{uuid.uuid4()}/approve", json={}).status_code == 404


# --- Out of scope and docs missing -------------------------------------------------------------


async def test_out_of_scope(client: TestClient, repos: FakeRepo) -> None:
    group_id = await add_group(repos, "K2 treks?", thumbs_down=True)
    body = client.post(
        f"/admin/groups/{group_id}/out-of-scope", json={"note": " We don't go to Pakistan. "}
    ).json()
    assert body["review_status"] == "out_of_scope"
    assert body["admin_note"] == "We don't go to Pakistan."
    assert body["flags"] == []
    assert client.get("/admin/review").json()["total"] == 0
    blank = client.post(f"/admin/groups/{group_id}/out-of-scope", json={"note": " "}).json()
    assert blank["admin_note"] is None


async def test_docs_missing_keeps_it_in_review(client: TestClient, repos: FakeRepo) -> None:
    group_id = await add_group(repos, "Drone at EBC?", thumbs_down=True)
    body = client.post(
        f"/admin/groups/{group_id}/docs-missing", json={"note": "Add a drone policy."}
    ).json()
    assert body["review_status"] == "needs_review"
    assert body["flags"] == ["docs_missing"]
    assert body["admin_note"] == "Add a drone policy."
    again = client.post(f"/admin/groups/{group_id}/docs-missing", json={"note": "Still."}).json()
    assert again["flags"] == ["docs_missing"]
    assert client.get("/admin/review").json()["total"] == 1


@pytest.mark.parametrize("note", ["", "   "])
async def test_docs_missing_needs_a_note(client: TestClient, repos: FakeRepo, note: str) -> None:
    group_id = await add_group(repos, "Drone at EBC?")
    assert (
        client.post(f"/admin/groups/{group_id}/docs-missing", json={"note": note}).status_code
        == 422
    )


@pytest.mark.parametrize("action", ["out-of-scope", "docs-missing"])
def test_actions_on_unknown_group(client: TestClient, action: str) -> None:
    response = client.post(f"/admin/groups/{uuid.uuid4()}/{action}", json={"note": "x"})
    assert response.status_code == 404


# --- Access ----------------------------------------------------------------------------------


async def test_review_needs_the_admin_token(client: TestClient, repos: FakeRepo) -> None:
    group_id = await add_group(repos, "Q?")
    del client.headers["Authorization"]
    assert client.get("/admin/review").status_code == 401
    assert client.get(f"/admin/groups/{group_id}").status_code == 401
    assert client.post(f"/admin/groups/{group_id}/approve", json={}).status_code == 401
    assert repos.verified.answers == {}


def test_no_database_is_503(app: FastAPI, client: TestClient) -> None:
    app.state.repos = None
    assert client.get("/admin/review").status_code == 503
