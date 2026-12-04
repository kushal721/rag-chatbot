"""CleanupRepo contract on the fake and on Postgres (same tests for both)."""

import uuid
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta

import pytest
from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool

from app.repo import Repos, postgres_repos
from app.repo.cleanup import REVIEW_DATE_PASSED
from app.repo.db import create_pool
from app.repo.question_groups import LatestAnswer
from app.repo.question_log import NewLogEntry
from app.repo.verified import NewVerifiedAnswer
from tests.fakes import KATHMANDU, FakeRepo

NOW = datetime(2027, 1, 9, 10, 0, tzinfo=KATHMANDU)
CUTOFF = NOW - timedelta(days=90)
DIM = 768


def axis(i: int) -> list[float]:
    v = [0.0] * DIM
    v[i] = 1.0
    return v


async def log(repos: Repos, at: datetime) -> tuple[int, uuid.UUID]:
    public_id = uuid.uuid4()
    log_id = await repos.question_log.insert(
        NewLogEntry(
            public_id=public_id,
            created_at=at,
            session_id="s",
            client_hash="c",
            question_masked="Q?",
            outcome="answered",
            llm_confidence=100,
            final_confidence=100,
            checks=None,
            draft_answer="A",
            answer_shown="A",
            sources=[],
            live_facts_used=[],
            fallback_reason=None,
            model="fake:fake",
            latency_ms=5,
        )
    )
    return log_id, public_id


class CleanupContract:
    """Subclasses provide a `repos` fixture."""

    async def test_deletes_old_logs_and_keeps_groups(self, repos: Repos) -> None:
        old_id, _ = await log(repos, CUTOFF - timedelta(days=1))
        group_id = await repos.question_groups.create(
            "Q?",
            axis(0),
            LatestAnswer(old_id, CUTOFF - timedelta(days=1), "A", 100, "answered"),
            "no_action",
        )
        await repos.question_log.set_group(old_id, group_id)
        _, kept = await log(repos, CUTOFF)  # exactly at the cutoff: kept
        await log(repos, NOW)

        assert await repos.cleanup.delete_logs_before(CUTOFF) == 1
        rows = await repos.reports.log_between(CUTOFF - timedelta(days=365), NOW + timedelta(1))
        assert [r.created_at for r in rows] == [CUTOFF, NOW]
        group = await repos.question_groups.get(group_id)
        assert group is not None
        assert (group.ask_count, group.canonical_question, group.latest_log_id) == (1, "Q?", None)
        # The kept rows still take feedback.
        target = await repos.question_log.set_feedback(kept, 1, since=CUTOFF)
        assert target is not None
        assert await repos.cleanup.delete_logs_before(CUTOFF) == 0

    async def test_flags_active_answers_past_review_by(self, repos: Repos) -> None:
        today = date(2027, 1, 9)
        overdue = await repos.verified.create(
            NewVerifiedAnswer("overdue", "A.", axis(1), review_by=date(2027, 1, 8))
        )
        due_today = await repos.verified.create(
            NewVerifiedAnswer("today", "A.", axis(2), review_by=today)
        )
        no_date = await repos.verified.create(NewVerifiedAnswer("none", "A.", axis(3)))
        flagged = await repos.verified.create(
            NewVerifiedAnswer("flagged", "A.", axis(4), review_by=date(2026, 1, 1))
        )
        await repos.verified.flag_recheck(flagged.id, "missing_live_field")
        retired = await repos.verified.create(
            NewVerifiedAnswer("retired", "A.", axis(5), review_by=date(2026, 1, 1))
        )
        await repos.verified.retire(retired.id)

        assert await repos.cleanup.flag_review_passed(today) == 1
        assert await repos.cleanup.flag_review_passed(today) == 0  # already flagged
        state = {}
        for a in (overdue, due_today, no_date, flagged, retired):
            got = await repos.verified.get(a.id)
            assert got is not None
            state[a.question] = (got.needs_recheck, got.recheck_reason)
        assert state == {
            "overdue": (True, REVIEW_DATE_PASSED),
            "today": (False, None),
            "none": (False, None),
            "flagged": (True, "missing_live_field"),  # its own reason is kept
            "retired": (False, None),
        }


class TestFakeCleanup(CleanupContract):
    @pytest.fixture
    def repos(self) -> Repos:
        return FakeRepo()


class TestPgCleanup(CleanupContract):
    @pytest.fixture
    async def pool(
        self, database_url: str, schema: str, db: AsyncConnection[DictRow]
    ) -> AsyncIterator[AsyncConnectionPool[AsyncConnection[DictRow]]]:
        pool = create_pool(database_url, schema=schema)
        await pool.open()
        try:
            yield pool
        finally:
            await pool.close()

    @pytest.fixture
    def repos(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> Repos:
        return postgres_repos(pool)
