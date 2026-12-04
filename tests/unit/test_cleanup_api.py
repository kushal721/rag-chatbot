"""POST /internal/cleanup (#32, NFR-4): log retention and verified answers past review_by."""

from collections.abc import Iterator
from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.main import create_app
from app.privacy import retention_cutoff
from app.repo.cleanup import REVIEW_DATE_PASSED
from app.repo.verified import NewVerifiedAnswer
from tests.admin_support import add_group, admin_client, admin_settings
from tests.fakes import FakeRepo, FixedClock

CRON = "test-cron-secret"
NOW = FixedClock().now()  # 2027-01-09 10:00 Kathmandu


@pytest.fixture
def repos() -> FakeRepo:
    return FakeRepo()


@pytest.fixture
def app() -> FastAPI:
    settings = admin_settings().model_copy(
        update={"cron_secret": SecretStr(CRON), "log_retention_days": 30}
    )
    return create_app(settings)


@pytest.fixture
def client(app: FastAPI, repos: FakeRepo) -> Iterator[TestClient]:
    with admin_client(app, repos, FixedClock()) as c:
        del c.headers["Authorization"]
        yield c


def test_retention_cutoff() -> None:
    assert retention_cutoff(NOW, 90) == NOW - timedelta(days=90)
    with pytest.raises(ValueError):
        retention_cutoff(NOW, 0)


async def test_cleanup(client: TestClient, repos: FakeRepo) -> None:
    old = await add_group(repos, "Old?", asks=2, at=NOW - timedelta(days=31))
    await add_group(repos, "New?", at=NOW - timedelta(days=29))
    overdue = await repos.verified.create(
        NewVerifiedAnswer("Overdue?", "A.", [1.0], review_by=date(2027, 1, 8))
    )

    response = client.post("/internal/cleanup", headers={"Authorization": f"Bearer {CRON}"})
    assert response.status_code == 200
    assert response.json() == {
        "cutoff": (NOW - timedelta(days=30)).isoformat(),
        "deleted_logs": 2,
        "flagged_verified": 1,
    }
    assert len(repos.question_log.entries) == 1
    group = repos.question_groups.groups[old]
    assert (group.ask_count, group.canonical_question) == (2, "Old?")
    answer = await repos.verified.get(overdue.id)
    assert answer is not None and answer.recheck_reason == REVIEW_DATE_PASSED

    again = client.post("/internal/cleanup", headers={"Authorization": f"Bearer {CRON}"})
    assert (again.json()["deleted_logs"], again.json()["flagged_verified"]) == (0, 0)


def test_needs_the_cron_secret(client: TestClient) -> None:
    assert client.post("/internal/cleanup").status_code == 401
    wrong = client.post("/internal/cleanup", headers={"Authorization": "Bearer nope"})
    assert wrong.status_code == 401


def test_admin_token_is_not_enough(app: FastAPI, repos: FakeRepo) -> None:
    with admin_client(app, repos, FixedClock()) as c:
        assert c.post("/internal/cleanup").status_code == 401


def test_without_cron_secret(repos: FakeRepo) -> None:
    with admin_client(create_app(admin_settings()), repos, FixedClock()) as c:
        response = c.post("/internal/cleanup", headers={"Authorization": f"Bearer {CRON}"})
        assert response.status_code == 503
