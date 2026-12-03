"""FastAPI app: factory, startup/shutdown resources and routers."""

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app import __version__
from app.api import admin, admin_live, chat
from app.business import BusinessConfigError, load_business_config
from app.clock import SystemClock
from app.config import Settings, get_settings
from app.embeddings import Embedder, create_embedder
from app.llm import LLM, create_llm
from app.pipeline.generate import load_prompt
from app.repo import postgres_repos
from app.repo.db import create_pool

logger = logging.getLogger(__name__)

HTTP_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


def _optional[T](name: str, factory: Callable[[], T]) -> T | None:
    """A provider client, or None when its key isn't set (development). Production refuses to
    start without the keys (Settings.missing_production_settings)."""
    try:
        return factory()
    except ValueError as exc:
        logger.warning("%s not configured: %s; POST /chat returns 503", name, exc)
        return None


class HealthResponse(BaseModel):
    status: str
    version: str


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    missing = settings.missing_production_settings()
    if missing:
        raise RuntimeError(f"Missing required settings for production: {', '.join(missing)}")
    business = load_business_config(settings.business_config_path)
    if business.timezone != settings.business_timezone:
        raise BusinessConfigError(
            f"business.json timezone {business.timezone!r} differs from BUSINESS_TIMEZONE "
            f"{settings.business_timezone!r}; set them to the same value"
        )
    logging.basicConfig(level=settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # One shared client for all outbound HTTP (LLM, embeddings, Sheets).
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as http:
            app.state.http = http
            embedder: Embedder | None = _optional(
                "embeddings", lambda: create_embedder(settings, http)
            )
            llm: LLM | None = _optional("LLM", lambda: create_llm(settings, http))
            app.state.embedder = embedder
            app.state.llm = llm
            app.state.pool = None
            app.state.repos = None
            if settings.database_url is not None:
                pool = create_pool(settings.database_url.get_secret_value())
                # wait=False: start even if the DB is briefly unreachable; requests that need
                # it fail gracefully instead (AGENTS.md rule 12).
                await pool.open(wait=False)
                app.state.pool = pool
                app.state.repos = postgres_repos(pool)
            logger.info(
                "startup complete",
                extra={"app_env": settings.app_env, "database": app.state.pool is not None},
            )
            try:
                yield
            finally:
                if app.state.pool is not None:
                    await app.state.pool.close()

    app = FastAPI(title="rag-chatbot", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.business = business
    app.state.clock = SystemClock()
    app.state.prompt = load_prompt()  # fail at startup, not on the first question
    app.state.login_throttle = admin.login_throttle(settings)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )

    app.include_router(chat.router)
    app.include_router(admin.login_router)
    app.include_router(admin.router)
    app.include_router(admin_live.router)

    @app.get("/health")
    async def health() -> HealthResponse:
        return HealthResponse(status="ok", version=__version__)

    return app


app = create_app()
