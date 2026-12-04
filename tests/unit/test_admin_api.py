"""POST /admin/login and the admin token guard (app/api/admin.py)."""

import logging
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi import Depends, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.api import admin, admin_live
from app.api.admin import require_admin
from app.config import Settings
from app.main import create_app
from tests.fakes import FixedClock

PASSWORD = "a long demo password"
TOKEN_SECRET = "test-admin-token-secret"


def settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "admin_password": PASSWORD,
        "admin_token_secret": TOKEN_SECRET,
        "client_hash_secret": "test-client-hash-secret",
    }
    return Settings(_env_file=None, **{**base, **overrides})


def protected_app(s: Settings) -> FastAPI:
    app = create_app(s)

    async def secret() -> dict[str, bool]:
        return {"ok": True}

    # Stands in for the admin routes that arrive with #22-#25.
    app.add_api_route("/admin/_probe", secret, dependencies=[Depends(require_admin)])
    return app


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def app() -> FastAPI:
    return protected_app(settings())


@pytest.fixture
def client(app: FastAPI, clock: FixedClock) -> Iterator[TestClient]:
    with TestClient(app) as c:
        app.state.clock = clock
        yield c


def login(client: TestClient, password: str = PASSWORD) -> Any:
    return client.post("/admin/login", json={"password": password})


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_login_gives_a_token_that_opens_admin_routes(client: TestClient) -> None:
    response = login(client)
    assert response.status_code == 200
    assert set(response.json()) == {"token"}
    token = response.json()["token"]

    assert client.get("/admin/_probe", headers=auth(token)).json() == {"ok": True}


def test_admin_routes_need_a_token(client: TestClient) -> None:
    for headers in ({}, auth("garbage"), {"Authorization": "Basic YWRtaW46eA=="}):
        response = client.get("/admin/_probe", headers=headers)
        assert response.status_code == 401
        assert response.headers["www-authenticate"].startswith("Bearer")


def test_token_expires_after_admin_token_hours(client: TestClient, clock: FixedClock) -> None:
    token = login(client).json()["token"]
    clock.advance(timedelta(hours=12))
    assert client.get("/admin/_probe", headers=auth(token)).status_code == 401


def test_token_from_another_secret_is_refused(clock: FixedClock) -> None:
    other = protected_app(settings(admin_token_secret="rotated-secret"))
    with TestClient(other) as c:
        other.state.clock = clock
        token = login(c).json()["token"]
    app = protected_app(settings())
    with TestClient(app) as c:
        app.state.clock = clock
        assert c.get("/admin/_probe", headers=auth(token)).status_code == 401


def test_wrong_password_is_401_and_never_logged(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        response = login(client, "guess-123")
    assert response.status_code == 401
    assert "token" not in response.text
    assert "guess-123" not in caplog.text
    assert "testclient" not in caplog.text  # the TestClient's "IP"
    failure = next(r for r in caplog.records if r.getMessage() == "admin login failed")
    assert isinstance(failure.__dict__["client_hash"], str)
    assert len(failure.__dict__["client_hash"]) == 16


def test_sixth_failure_is_429_with_retry_after(client: TestClient, clock: FixedClock) -> None:
    for _ in range(5):
        assert login(client, "wrong").status_code == 401

    blocked = login(client)  # even the right password is refused now
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) == 15 * 60

    clock.advance(timedelta(minutes=15))
    assert login(client).status_code == 200


def test_successful_login_clears_failures(client: TestClient) -> None:
    for _ in range(4):
        login(client, "wrong")
    assert login(client).status_code == 200
    for _ in range(4):
        assert login(client, "wrong").status_code == 401
    assert login(client).status_code == 200


def test_throttle_follows_settings(clock: FixedClock) -> None:
    app = create_app(settings(admin_login_max_attempts=2, admin_login_window_minutes=1))
    with TestClient(app) as c:
        app.state.clock = clock
        login(c, "x")
        login(c, "x")
        response = login(c)
    assert response.status_code == 429
    assert response.headers["retry-after"] == "60"


@pytest.mark.parametrize("payload", [{}, {"password": ""}, {"password": "x" * 257}])
def test_login_validation(client: TestClient, payload: dict[str, Any]) -> None:
    assert client.post("/admin/login", json=payload).status_code == 422


def test_admin_not_configured_is_503() -> None:
    app = protected_app(settings(admin_password=None, admin_token_secret=None))
    with TestClient(app) as c:
        assert login(c).status_code == 503
        assert c.get("/admin/_probe", headers=auth("x")).status_code == 503


def test_every_admin_route_requires_the_token() -> None:
    """Guards the routes added later (#22-#26): only /admin/login and /admin/access (#80) may
    skip require_admin."""
    assert [r.path for r in admin.login_router.routes if isinstance(r, APIRoute)] == [
        "/admin/login",
        "/admin/access",
    ]
    guarded = [admin.router, admin_live.router]
    for router in guarded:
        assert any(d.dependency is require_admin for d in router.dependencies)
        for route in router.routes:
            assert isinstance(route, APIRoute)
            assert any(d.call is require_admin for d in route.dependant.dependencies), route.path
    paths = set(create_app(settings()).openapi()["paths"])
    assert {p for p in paths if p.startswith("/admin")} == {
        "/admin/login",
        "/admin/access",
        *(r.path for router in guarded for r in router.routes if isinstance(r, APIRoute)),
    }
