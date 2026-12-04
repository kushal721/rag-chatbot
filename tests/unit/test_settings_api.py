"""Admin settings (#27): switching the bot off and on; read-only server config."""

import uuid
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import create_app
from tests.admin_support import admin_client, admin_settings
from tests.fakes import FakeRepo, FixedClock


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


def test_bot_is_on_until_switched_off(client: TestClient, repos: FakeRepo) -> None:
    body = client.get("/admin/settings").json()
    assert body["bot_enabled"] is True
    assert body["config"]["MAX_QUESTIONS_PER_SESSION_PER_DAY"] == 30
    assert body["config"]["LIVE_DATA_STALE_DAYS"] == 14
    assert not any("SECRET" in k or "PASSWORD" in k or "KEY" in k for k in body["config"])

    off = client.put("/admin/settings", json={"bot_enabled": False})
    assert off.json()["bot_enabled"] is False
    assert repos.settings.values["bot_enabled"] is False
    assert client.get("/admin/settings").json()["bot_enabled"] is False
    assert client.put("/admin/settings", json={"bot_enabled": True}).json()["bot_enabled"] is True


@pytest.mark.parametrize("body", [{}, {"bot_enabled": "maybe"}, {"bot_enabled": None}])
def test_bad_settings(client: TestClient, body: dict[str, object]) -> None:
    assert client.put("/admin/settings", json=body).status_code == 422


def test_chat_while_switched_off(client: TestClient, repos: FakeRepo) -> None:
    client.put("/admin/settings", json={"bot_enabled": False})
    del client.headers["Authorization"]
    response = client.post(
        "/chat", json={"session_id": str(uuid.uuid4()), "message": "How much is the ABC trek?"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["type"] == "fallback"
    assert "WhatsApp" in body["message"]
    assert "confidence" not in body
    [entry] = repos.question_log.entries.values()
    assert (entry.outcome, entry.fallback_reason) == ("fallback", "bot_disabled")
    assert repos.question_groups.groups == {}  # not in the review queue


def test_needs_the_admin_token(client: TestClient) -> None:
    del client.headers["Authorization"]
    assert client.get("/admin/settings").status_code == 401
    assert client.put("/admin/settings", json={"bot_enabled": False}).status_code == 401
