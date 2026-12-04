"""Admin evaluation runs (#29): list and detail, as published by eval_runner --publish."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import create_app
from app.repo.eval_cases import EvalCaseDef
from app.repo.eval_runs import EvalRun, PublishedResult
from tests.admin_support import admin_client, admin_settings
from tests.fakes import FakeRepo, FixedClock

T0 = datetime(2027, 1, 4, 1, 30, tzinfo=UTC)
ALTITUDE = EvalCaseDef("abc-max-altitude", "How high is ABC?", "docs_fact", "answer", ("4,130",))
K2 = EvalCaseDef("k2-out-of-scope", "K2?", "out_of_scope", "fallback")


def totals(correct: int, wrong: int) -> dict[str, object]:
    n = correct + wrong
    return {
        "cases": n,
        "correct": correct,
        "safe_fallback": 0,
        "wrong": wrong,
        "correct_rate": correct / n,
        "safe_fallback_rate": 0.0,
        "wrong_rate": wrong / n,
        "answer_rate": 1.0,
        "calibration_final": correct / n,
        "calibration_llm": None,
        "checks_saved": 0,
        "by_category": {"docs_fact": {"cases": 1}},
    }


def run(days: int, t: dict[str, object] | None) -> EvalRun:
    started = T0 + timedelta(days=days)
    return EvalRun(
        uuid.uuid4(),
        started,
        None if t is None else started + timedelta(minutes=4),
        "groq:openai/gpt-oss-120b",
        "gemini-embedding-001",
        {"verified_direct_threshold": 0.8, "pipeline_now": "2027-01-09T10:00:00+05:45"},
        "abc1234",
        t,
    )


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


async def publish(repos: FakeRepo, r: EvalRun, altitude: str = "correct") -> None:
    await repos.eval_runs.publish(
        r,
        [
            PublishedResult(K2, "fallback", "correct", None, None, "Sorry.", None),
            PublishedResult(ALTITUDE, "answered", altitude, 100, 100, "ABC is 4,000 m.", "missing"),
        ],
    )


async def test_list_newest_first(client: TestClient, repos: FakeRepo) -> None:
    first, second = run(0, totals(2, 0)), run(7, totals(1, 1))
    await publish(repos, first)
    await publish(repos, second, altitude="wrong")

    body = client.get("/admin/reports/eval").json()
    assert (body["page"], body["page_size"], body["total"]) == (1, 20, 2)
    assert [i["id"] for i in body["items"]] == [str(second.id), str(first.id)]
    newest = body["items"][0]
    assert newest["wrong"] == 1 and newest["wrong_rate"] == 0.5
    assert newest["model"] == "groq:openai/gpt-oss-120b" and newest["git_sha"] == "abc1234"
    assert newest["calibration_llm"] is None
    assert "by_category" not in newest
    assert client.get("/admin/reports/eval?page=2").json()["items"] == []
    assert client.get("/admin/reports/eval?page=0").status_code == 422


async def test_detail_with_change_vs_previous(client: TestClient, repos: FakeRepo) -> None:
    first, second = run(0, totals(2, 0)), run(7, totals(1, 1))
    await publish(repos, first)
    await publish(repos, second, altitude="wrong")

    body = client.get(f"/admin/reports/eval/{second.id}").json()
    assert body["run"]["id"] == str(second.id)
    assert body["previous"]["id"] == str(first.id)
    assert body["settings"]["pipeline_now"] == "2027-01-09T10:00:00+05:45"
    assert body["totals"]["by_category"] == {"docs_fact": {"cases": 1}}
    wrong = next(c for c in body["changes"] if c["key"] == "wrong_rate")
    assert wrong == {
        "key": "wrong_rate",
        "label": "Wrong",
        "current": 0.5,
        "previous": 0.0,
        "delta": 50.0,
    }
    assert [(r["case"], r["verdict"]) for r in body["results"]] == [
        ("abc-max-altitude", "wrong"),
        ("k2-out-of-scope", "correct"),
    ]
    altitude = body["results"][0]
    assert (altitude["question"], altitude["expected_outcome"], altitude["outcome"]) == (
        "How high is ABC?",
        "answer",
        "answered",
    )
    assert (altitude["llm_confidence"], altitude["answer"], altitude["notes"]) == (
        100,
        "ABC is 4,000 m.",
        "missing",
    )

    oldest = client.get(f"/admin/reports/eval/{first.id}").json()
    assert oldest["previous"] is None and oldest["changes"] == []


async def test_unfinished_run(client: TestClient, repos: FakeRepo) -> None:
    unfinished = run(0, None)
    repos.eval_runs.runs[unfinished.id] = unfinished
    body = client.get(f"/admin/reports/eval/{unfinished.id}").json()
    assert body["totals"] is None and body["run"]["cases"] is None and body["results"] == []


def test_unknown_run(client: TestClient) -> None:
    assert client.get(f"/admin/reports/eval/{uuid.uuid4()}").status_code == 404
    assert client.get("/admin/reports/eval/not-a-uuid").status_code == 422


def test_requires_admin(app: FastAPI, repos: FakeRepo) -> None:
    with admin_client(app, repos, FixedClock()) as c:
        del c.headers["Authorization"]
        assert c.get("/admin/reports/eval").status_code == 401
        assert c.get(f"/admin/reports/eval/{uuid.uuid4()}").status_code == 401
