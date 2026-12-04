"""POST /chat and GET /suggestions (app/api/chat.py): public shape only (NFR-6)."""

import json
import uuid
from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.pipeline.fallback import MAX_SUGGESTIONS, suggestions
from app.repo.documents import NewChunk, NewDocument
from tests.fakes import FakeEmbedder, FakeLLM, FakeQuestionGroup, FakeRepo, FixedClock

CHUNK = "Annapurna Base Camp sits at 4,130 m above sea level."
QUESTION = "How high is Annapurna Base Camp?"
SESSION = "6f1c2b7e-0000-4000-8000-000000000001"
PUBLIC_KEYS = {"log_id", "type", "message", "sources", "related_questions"}
# Words that must never appear in a public response (AGENTS.md rule 4).
INTERNAL = ("confidence", "draft", "checks", "reason", "SC-", "similarity", "chunk_id")


def settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {"retrieval_min_similarity": 0.3}
    return Settings(_env_file=None, **{**base, **overrides})


def reply(**overrides: Any) -> str:
    data: dict[str, Any] = {
        "answer": "Annapurna Base Camp is at 4,130 m.",
        "confidence": 100,
        "cited_sources": ["D1"],
        "used_live_facts": [],
        "needs_clarification": False,
        "clarifying_question": None,
        "reason": "Stated in D1 with full confidence.",
    }
    return json.dumps({**data, **overrides})


def wire(app: FastAPI, llm: FakeLLM, repos: FakeRepo | None = None) -> FakeRepo:
    repos = repos or FakeRepo()
    app.state.repos = repos
    app.state.embedder = FakeEmbedder()
    app.state.llm = llm
    app.state.clock = FixedClock()
    return repos


async def add_document(repos: FakeRepo) -> None:
    embedder = FakeEmbedder()
    await repos.documents.store_version(
        NewDocument(
            "abc-trek", "Annapurna Base Camp Trek", None, None, date(2027, 1, 1), None, None
        ),
        [NewChunk(0, CHUNK, None, 3, 3, embedder.vector(CHUNK))],
    )


@pytest.fixture
def repos() -> FakeRepo:
    return FakeRepo()


@pytest.fixture
def app() -> FastAPI:
    return create_app(settings())


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


async def test_chat_answer_has_only_public_fields(
    app: FastAPI, client: TestClient, repos: FakeRepo
) -> None:
    await add_document(repos)
    wire(app, FakeLLM(reply()), repos)

    response = client.post("/chat", json={"session_id": SESSION, "message": QUESTION})

    assert response.status_code == 200
    body = response.json()
    assert set(body) == PUBLIC_KEYS
    assert body["type"] == "answer"
    assert body["message"] == "Annapurna Base Camp is at 4,130 m."
    assert body["sources"] == [
        {"kind": "document", "label": "Annapurna Base Camp Trek", "page": 3, "snippet": CHUNK}
    ]
    assert body["related_questions"] == []
    uuid.UUID(body["log_id"])
    for word in INTERNAL:
        assert word not in response.text


async def test_chat_fallback_hides_the_draft(
    app: FastAPI, client: TestClient, repos: FakeRepo
) -> None:
    await add_document(repos)
    repos.question_groups.add(
        FakeQuestionGroup("What permits do I need?", review_status="approved")
    )
    wire(app, FakeLLM(reply(confidence=90, answer="Secret draft at 4,130 m.")), repos)

    response = client.post("/chat", json={"session_id": SESSION, "message": QUESTION})

    body = response.json()
    assert set(body) == PUBLIC_KEYS
    assert body["type"] == "fallback"
    assert body["sources"] == []
    assert body["related_questions"] == ["What permits do I need?"]
    assert "Secret draft" not in response.text
    for word in INTERNAL:
        assert word not in response.text


def test_chat_error_reply(app: FastAPI, client: TestClient, repos: FakeRepo) -> None:
    class Broken(FakeEmbedder):
        async def embed(self, texts: Any, task: Any) -> list[list[float]]:
            raise RuntimeError("boom")

    wire(app, FakeLLM(), repos)
    app.state.embedder = Broken()

    response = client.post("/chat", json={"session_id": SESSION, "message": QUESTION})

    assert response.status_code == 200
    assert response.json()["type"] == "error"
    assert "boom" not in response.text


@pytest.mark.parametrize(
    "payload",
    [
        {"session_id": "not-a-uuid", "message": QUESTION},
        {"session_id": SESSION, "message": ""},
        {"session_id": SESSION, "message": "   "},
        {"session_id": SESSION, "message": "x" * 501},
        {"session_id": SESSION},
    ],
)
def test_chat_validation(app: FastAPI, client: TestClient, payload: dict[str, Any]) -> None:
    wire(app, FakeLLM())
    assert client.post("/chat", json=payload).status_code == 422


def test_message_length_follows_setting() -> None:
    app = create_app(settings(max_question_chars=10))
    with TestClient(app) as client:
        wire(app, FakeLLM())
        long = client.post("/chat", json={"session_id": SESSION, "message": "x" * 11})
        ok = client.post("/chat", json={"session_id": SESSION, "message": "x" * 10})
    assert long.status_code == 422
    assert ok.status_code == 200


def test_chat_unavailable_without_providers(client: TestClient) -> None:
    # No DATABASE_URL and no keys in test settings.
    response = client.post("/chat", json={"session_id": SESSION, "message": QUESTION})
    assert response.status_code == 503


def test_chat_cors_preflight_for_allowed_origin() -> None:
    app = create_app(settings(allowed_origins="https://demo.vercel.app"))
    with TestClient(app) as client:
        allowed = client.options(
            "/chat",
            headers={
                "Origin": "https://demo.vercel.app",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
        denied = client.options(
            "/chat",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
        )
    assert allowed.headers["access-control-allow-origin"] == "https://demo.vercel.app"
    assert "access-control-allow-origin" not in denied.headers


# --- Suggestions ----------------------------------------------------------------------------


def test_suggestions_are_starters_without_database(app: FastAPI, client: TestClient) -> None:
    response = client.get("/suggestions")
    starters = list(app.state.business.starter_questions)
    assert response.json() == {"questions": starters[:MAX_SUGGESTIONS]}


def test_suggestions_put_approved_groups_first(
    app: FastAPI, client: TestClient, repos: FakeRepo
) -> None:
    repos.question_groups.add(FakeQuestionGroup("Do you rent sleeping bags?", 9, "approved"))
    repos.question_groups.add(FakeQuestionGroup("Unreviewed question?", 50, "needs_review"))
    wire(app, FakeLLM(), repos)

    questions = client.get("/suggestions").json()["questions"]

    assert questions[0] == "Do you rent sleeping bags?"
    assert "Unreviewed question?" not in questions
    assert len(questions) == MAX_SUGGESTIONS


def test_suggestions_survive_a_failed_lookup(app: FastAPI, client: TestClient) -> None:
    class Broken:
        async def top_approved_questions(self, *, limit: int) -> list[str]:
            raise RuntimeError("db down")

    repos = wire(app, FakeLLM())
    object.__setattr__(repos, "question_groups", Broken())

    response = client.get("/suggestions")

    assert response.status_code == 200
    assert len(response.json()["questions"]) == MAX_SUGGESTIONS


def test_suggestions_skip_duplicates_and_cap() -> None:
    assert suggestions(
        ["What permits do I need?", "what permits do I need"],
        ["What permits do I need?", "B?", "C?", "D?", "E?"],
    ) == ("What permits do I need?", "B?", "C?", "D?")


async def test_chat_logs_the_question_in_the_background(
    app: FastAPI, client: TestClient, repos: FakeRepo
) -> None:
    await add_document(repos)
    wire(app, FakeLLM(reply(confidence=90)), repos)

    body = client.post(
        "/chat", json={"session_id": SESSION, "message": f"{QUESTION} Mail me at a@b.example"}
    ).json()

    [(log_id, entry)] = repos.question_log.entries.items()
    assert str(entry.public_id) == body["log_id"]
    assert entry.session_id == SESSION
    assert entry.question_masked.endswith("Mail me at [email]")
    assert entry.draft_answer == "Annapurna Base Camp is at 4,130 m."  # saved though not shown
    assert entry.final_confidence == 90
    group_id = repos.question_log.group_ids[log_id]
    group = await repos.question_groups.get(group_id)
    assert group is not None and group.review_status == "needs_review"


def test_logged_questions_count_toward_the_session_limit() -> None:
    app = create_app(settings(max_questions_per_session_per_day=2))
    with TestClient(app) as client:
        wire(app, FakeLLM())
        types = [
            client.post("/chat", json={"session_id": SESSION, "message": "Dog?"}).json()["type"]
            for _ in range(3)
        ]
    assert types == ["fallback", "fallback", "limit"]


# --- Feedback -------------------------------------------------------------------------------


async def test_feedback_thumbs_down_flags_the_group(
    app: FastAPI, client: TestClient, repos: FakeRepo
) -> None:
    await add_document(repos)
    wire(app, FakeLLM(reply()), repos)
    log_id = client.post("/chat", json={"session_id": SESSION, "message": QUESTION}).json()[
        "log_id"
    ]

    response = client.post("/feedback", json={"log_id": log_id, "value": -1})

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    [group] = repos.question_groups.groups.values()
    assert (group.review_status, group.flags) == ("needs_review", ("thumbs_down",))


def test_feedback_unknown_answer_is_404(app: FastAPI, client: TestClient) -> None:
    wire(app, FakeLLM())
    response = client.post("/feedback", json={"log_id": str(uuid.uuid4()), "value": 1})
    assert response.status_code == 404


@pytest.mark.parametrize(
    "payload",
    [
        {"log_id": "nope", "value": 1},
        {"log_id": SESSION, "value": 0},
        {"log_id": SESSION, "value": 2},
        {"log_id": SESSION, "value": True},
        {"log_id": SESSION, "value": 1.0},
        {"log_id": SESSION, "value": "1"},
        {"log_id": SESSION},
    ],
)
def test_feedback_validation(app: FastAPI, client: TestClient, payload: dict[str, Any]) -> None:
    wire(app, FakeLLM())
    assert client.post("/feedback", json=payload).status_code == 422


def test_feedback_unavailable_without_database(client: TestClient) -> None:
    response = client.post("/feedback", json={"log_id": SESSION, "value": 1})
    assert response.status_code == 503


def test_feedback_database_error_is_503(app: FastAPI, client: TestClient) -> None:
    repos = wire(app, FakeLLM())

    async def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("db down")

    repos.question_log.set_feedback = broken  # type: ignore[method-assign]
    response = client.post("/feedback", json={"log_id": SESSION, "value": 1})
    assert response.status_code == 503
    assert "db down" not in response.text
