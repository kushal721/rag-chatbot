"""GET /admin/questions, GET /admin/access and read-only public admin (#80, ADR-0011)."""

import typing
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.api import admin, admin_live
from app.main import create_app
from app.repo.question_log import OUTCOMES, NewLogEntry
from tests.admin_support import T0, admin_client, admin_settings
from tests.fakes import FakeRepo, FixedClock


def logged(question: str, minutes: int, **changes: Any) -> NewLogEntry:
    fields: dict[str, Any] = {
        "public_id": uuid.uuid4(),
        "created_at": T0 + timedelta(minutes=minutes),
        "session_id": "guest-a",
        "client_hash": "c1",
        "question_masked": question,
        "outcome": "fallback",
        "llm_confidence": 95,
        "final_confidence": 95,
        "checks": None,
        "draft_answer": "A draft the visitor didn't see.",
        "answer_shown": None,
        "sources": None,
        "live_facts_used": [],
        "fallback_reason": "low_confidence",
        "model": "groq:test",
        "latency_ms": 900,
    }
    fields.update(changes)
    return NewLogEntry(**fields)


@pytest.fixture
def repos() -> FakeRepo:
    return FakeRepo()


@pytest.fixture
def client(repos: FakeRepo) -> Iterator[TestClient]:
    with admin_client(create_app(admin_settings()), repos, FixedClock()) as c:
        yield c


@pytest.fixture
def public(repos: FakeRepo) -> Iterator[TestClient]:
    """Signed out, with ADMIN_PUBLIC_READ on."""
    settings = admin_settings().model_copy(update={"admin_public_read": True})
    with admin_client(create_app(settings), repos, FixedClock()) as c:
        del c.headers["Authorization"]
        yield c


async def test_every_question_newest_first(client: TestClient, repos: FakeRepo) -> None:
    near = logged("Is ABC hard? Mail [email]", 1)
    shown = logged(
        "How long is ABC?",
        2,
        session_id="guest-b",
        outcome="answered",
        llm_confidence=100,
        final_confidence=100,
        draft_answer=None,
        answer_shown="10 days.",
        fallback_reason=None,
    )
    log_id = await repos.question_log.insert(near)
    await repos.question_log.insert(shown)
    group = uuid.uuid4()
    await repos.question_log.set_group(log_id, group)

    body = client.get("/admin/questions").json()
    assert (body["page"], body["page_size"], body["total"]) == (1, 20, 2)
    assert body["items"][0] == {
        "id": str(shown.public_id),
        "asked_at": "2027-01-08T06:02:00Z",
        "guest": "guest-b",
        "question": "How long is ABC?",
        "outcome": "answered",
        "llm_confidence": 100,
        "confidence": 100,
        "answer": "10 days.",
        "draft": None,
        "fallback_reason": None,
        "group_id": None,
        "feedback": None,
    }
    second = body["items"][1]
    assert (second["draft"], second["confidence"]) == ("A draft the visitor didn't see.", 95)
    assert second["group_id"] == str(group)
    assert "client_hash" not in second and "checks" not in second


async def test_filters_and_pages(
    client: TestClient, repos: FakeRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    for i, (q, guest, outcome) in enumerate(
        [
            ("ABC price?", "guest-a", "fallback"),
            ("ABC days?", "guest-b", "answered"),
            ("Permits?", "guest-a", "answered"),
        ]
    ):
        await repos.question_log.insert(logged(q, i, session_id=guest, outcome=outcome))

    def questions(query: str) -> list[str]:
        return [i["question"] for i in client.get(f"/admin/questions?{query}").json()["items"]]

    assert questions("outcome=answered") == ["Permits?", "ABC days?"]
    assert questions("guest=guest-a") == ["Permits?", "ABC price?"]
    assert questions("q=abc") == ["ABC days?", "ABC price?"]
    assert questions("q=%20%20") == ["Permits?", "ABC days?", "ABC price?"]  # blank: no filter
    assert questions("q=abc&guest=guest-a&outcome=fallback") == ["ABC price?"]

    monkeypatch.setattr(admin, "PAGE_SIZE", 2)
    page2 = client.get("/admin/questions?page=2").json()
    assert (page2["total"], [i["question"] for i in page2["items"]]) == (3, ["ABC price?"])


@pytest.mark.parametrize("query", ["outcome=maybe", "page=0", "guest=", "q=" + "x" * 201])
def test_bad_query(client: TestClient, query: str) -> None:
    assert client.get(f"/admin/questions?{query}").status_code == 422


def test_outcome_filter_matches_the_logged_outcomes() -> None:
    hints = typing.get_type_hints(admin.all_questions)
    assert set(typing.get_args(typing.get_args(hints["outcome"])[0])) == set(OUTCOMES)


def test_needs_a_token_by_default(repos: FakeRepo) -> None:
    with admin_client(create_app(admin_settings()), repos, FixedClock()) as c:
        del c.headers["Authorization"]
        assert c.get("/admin/questions").status_code == 401
        assert c.get("/admin/access").json() == {"public_read": False}


async def test_public_read_opens_every_read_route_and_no_write_route(
    public: TestClient, repos: FakeRepo
) -> None:
    await repos.question_log.insert(logged("Is ABC hard?", 1))
    assert public.get("/admin/access").json() == {"public_read": True}
    assert public.get("/admin/questions").json()["total"] == 1
    assert public.get("/admin/review").status_code == 200
    assert public.get("/admin/settings").status_code == 200
    assert public.get("/admin/live").status_code == 200
    assert public.get("/admin/questions", headers={"Authorization": "Bearer bad"}).status_code == (
        200
    )

    probe = str(uuid.uuid4())
    writes = 0
    for router in (admin.router, admin_live.router):
        for route in router.routes:
            assert isinstance(route, APIRoute)
            for method in route.methods - {"GET", "HEAD"}:
                path = route.path.replace("{group_id}", probe).replace("{answer_id}", probe)
                path = path.replace("{document_id}", probe).replace("{dataset}", "x")
                path = path.replace("{key}", "k").replace("{run_id}", probe)
                response = public.request(method, path, json={})
                assert response.status_code == 401, (method, path)
                writes += 1
    assert writes >= 15
    assert await repos.settings.get("bot_enabled") is None  # nothing changed


def test_public_read_without_admin_secrets(repos: FakeRepo) -> None:
    """A read-only deployment needs no password; signing in and writes stay unavailable."""
    settings = admin_settings().model_copy(
        update={"admin_public_read": True, "admin_password": None, "admin_token_secret": None}
    )
    with admin_client(create_app(settings), repos, FixedClock()) as c:
        del c.headers["Authorization"]
        assert c.get("/admin/questions").status_code == 200
        assert c.put("/admin/settings", json={"bot_enabled": False}).status_code == 503
