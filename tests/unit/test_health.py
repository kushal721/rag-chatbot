"""App factory, lifespan resources and GET /health."""

import httpx
import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.config import Settings
from app.main import create_app


def settings(**overrides: str) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


def test_health_ok() -> None:
    with TestClient(create_app(settings())) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_shared_http_client_lives_for_app_lifetime() -> None:
    app = create_app(settings())
    with TestClient(app):
        http = app.state.http
        assert isinstance(http, httpx.AsyncClient)
        assert not http.is_closed
    assert http.is_closed


def test_cors_allows_only_configured_origins() -> None:
    app = create_app(settings(allowed_origins="https://demo.vercel.app"))  # type: ignore[arg-type]
    with TestClient(app) as client:
        allowed = client.get("/health", headers={"Origin": "https://demo.vercel.app"})
        denied = client.get("/health", headers={"Origin": "https://evil.example"})
    assert allowed.headers["access-control-allow-origin"] == "https://demo.vercel.app"
    assert "access-control-allow-origin" not in denied.headers


def test_production_without_secrets_refuses_to_start() -> None:
    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"):
        create_app(settings(app_env="production"))  # type: ignore[arg-type]
