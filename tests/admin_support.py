"""Shared setup for the admin API tests: settings, a signed-in client, seeded data."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth import issue_token
from app.config import Settings
from app.repo.live_data import DatasetDef, FieldDef
from app.repo.question_groups import LatestAnswer, ReviewStatus
from app.repo.question_log import NewLogEntry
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


def admin_settings() -> Settings:
    return Settings(
        _env_file=None,
        admin_password="pw",
        admin_token_secret=SECRET,
        retrieval_min_similarity=0.3,
    )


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


@contextmanager
def admin_client(app: FastAPI, repos: FakeRepo, clock: FixedClock) -> Iterator[TestClient]:
    """A client signed in as admin, with the fakes wired in after startup."""
    with TestClient(app) as c:
        app.state.repos = repos
        app.state.clock = clock
        app.state.embedder = FakeEmbedder()
        app.state.llm = FakeLLM()
        c.headers["Authorization"] = f"Bearer {issue_token(SECRET, clock.now(), 1).token}"
        yield c
