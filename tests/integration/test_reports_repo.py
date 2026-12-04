"""ReportsRepo contract on the fake and on Postgres (same tests for both)."""

import uuid
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta

import pytest
from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool

from app.repo import Repos, postgres_repos
from app.repo.db import create_pool
from app.repo.live_data import DatasetDef, FieldDef
from app.repo.question_groups import LatestAnswer, ReviewStatus
from app.repo.question_log import NewLogEntry
from app.repo.reports import ActionRow, FreshnessCounts
from app.repo.review import NewEvalCase
from app.repo.verified import NewVerifiedAnswer
from tests.fakes import KATHMANDU, FakeRepo

NOW = datetime(2027, 1, 9, 10, 0, tzinfo=KATHMANDU)
DIM = 768


def axis(i: int) -> list[float]:
    v = [0.0] * DIM
    v[i] = 1.0
    return v


async def log(
    repos: Repos,
    at: datetime,
    *,
    outcome: str = "fallback",
    session: str | None = "s1",
    llm: int | None = 100,
    final: int | None = 70,
    latency: int = 100,
    live: tuple[str, ...] = (),
) -> tuple[int, uuid.UUID]:
    public_id = uuid.uuid4()
    log_id = await repos.question_log.insert(
        NewLogEntry(
            public_id=public_id,
            created_at=at,
            session_id=session,
            client_hash="c",
            question_masked="Q?",
            outcome=outcome,
            llm_confidence=llm,
            final_confidence=final,
            checks=None,
            draft_answer="D",
            answer_shown="A" if outcome in ("answered", "verified") else None,
            sources=[],
            live_facts_used=list(live),
            fallback_reason=None if outcome in ("answered", "verified") else "low_confidence",
            model="fake:fake",
            latency_ms=latency,
        )
    )
    return log_id, public_id


async def group(
    repos: Repos,
    question: str,
    *,
    asks: int = 1,
    at: datetime = NOW,
    status: ReviewStatus = "needs_review",
    axis_i: int = 0,
    live: tuple[str, ...] = (),
) -> uuid.UUID:
    log_id, _ = await log(repos, at, live=live)
    latest = LatestAnswer(log_id, at, "D", 70, "fallback")
    group_id = await repos.question_groups.create(question, axis(axis_i), latest, status)
    await repos.question_log.set_group(log_id, group_id)
    for i in range(1, asks):
        when = at + timedelta(minutes=i)
        log_id, _ = await log(repos, when, live=live)
        await repos.question_groups.record_ask(
            group_id,
            LatestAnswer(log_id, when, "D", 70, "fallback"),
            seen_status=status,
            new_status=status,
        )
        await repos.question_log.set_group(log_id, group_id)
    return group_id


class ReportsContract:
    """Subclasses provide a `repos` fixture."""

    async def test_log_between_is_half_open_and_ordered(self, repos: Repos) -> None:
        await log(repos, NOW - timedelta(seconds=1), outcome="answered", latency=1)
        await log(repos, NOW + timedelta(hours=1), outcome="error", llm=None, final=None)
        await log(repos, NOW, outcome="verified", session=None, latency=5)
        await log(repos, NOW + timedelta(days=1), outcome="fallback")

        rows = await repos.reports.log_between(NOW, NOW + timedelta(days=1))
        assert [r.outcome for r in rows] == ["verified", "error"]
        first = rows[0]
        assert (first.created_at, first.session_id, first.latency_ms) == (NOW, None, 5)
        assert (rows[1].llm_confidence, rows[1].final_confidence) == (None, None)
        assert await repos.reports.log_between(NOW, NOW) == []

    async def test_feedback_and_group_on_rows(self, repos: Repos) -> None:
        _, shown = await log(repos, NOW, outcome="answered", final=100)
        group_id = await group(repos, "G?", at=NOW + timedelta(minutes=1))
        await repos.question_log.set_feedback(shown, -1, since=NOW - timedelta(days=1))

        rows = await repos.reports.log_between(NOW, NOW + timedelta(hours=1))
        assert [(r.feedback, r.group_id) for r in rows] == [(-1, None), (None, group_id)]

    async def test_last_log(self, repos: Repos) -> None:
        for i in range(5):
            await log(repos, NOW + timedelta(minutes=i), latency=i)
        rows = await repos.reports.last_log(3)
        assert [r.latency_ms for r in rows] == [2, 3, 4]
        assert len(await repos.reports.last_log(50)) == 5

    async def test_groups_and_unanswered(self, repos: Repos) -> None:
        few = await group(repos, "few", asks=1, axis_i=1)
        many = await group(repos, "many", asks=3, axis_i=2)
        old = await group(repos, "tie old", asks=2, at=NOW - timedelta(days=1), axis_i=3)
        new = await group(repos, "tie new", asks=2, axis_i=4)
        approved = await group(repos, "approved", asks=9, status="approved", axis_i=5)

        rows = await repos.reports.groups([many, approved, uuid.uuid4()])
        assert {r.id: (r.canonical_question, r.ask_count, r.review_status) for r in rows} == {
            many: ("many", 3, "needs_review"),
            approved: ("approved", 9, "approved"),
        }
        assert await repos.reports.groups([]) == []

        waiting = await repos.reports.unanswered(3)
        assert [r.id for r in waiting] == [many, new, old]
        assert waiting[0].last_asked == NOW + timedelta(minutes=2)
        assert waiting[0].flags == ()
        assert [r.id for r in await repos.reports.unanswered(10)][-1] == few

    async def test_review_actions(self, repos: Repos) -> None:
        a = await group(repos, "a", axis_i=1)
        b = await group(repos, "b", axis_i=2)
        c = await group(repos, "c", axis_i=3)
        await repos.review.mark_docs_missing(a, None, at=NOW - timedelta(days=2))
        await repos.review.mark_out_of_scope(b, "K2", at=NOW)
        await repos.review.approve(
            a,
            NewVerifiedAnswer("a", "A.", ()),
            NewEvalCase("a", []),
            edited=True,
            at=NOW + timedelta(hours=1),
        )
        await repos.review.approve(
            c,
            NewVerifiedAnswer("c", "C.", ()),
            NewEvalCase("c", []),
            edited=False,
            at=NOW + timedelta(hours=2),
        )

        actions = await repos.reports.review_actions(NOW, NOW + timedelta(hours=2))
        assert actions == [
            ActionRow(b, "out_of_scope", None, NOW),
            ActionRow(a, "approved", True, NOW + timedelta(hours=1)),
        ]

    async def test_freshness(self, repos: Repos) -> None:
        empty = await repos.reports.freshness(date(2027, 1, 9))
        assert empty == FreshnessCounts(0, 0)

        await repos.live_data.create_dataset(
            DatasetDef("trek_prices", "Prices", "key", (FieldDef("price_usd", "money"),))
        )
        await repos.live_data.upsert_fact("trek_prices", "abc", {"price_usd": 950}, "seed")
        await group(repos, "price", axis_i=1, live=("trek_prices:abc:price_usd",))
        await group(repos, "other", axis_i=2)
        await repos.live_data.upsert_fact("trek_prices", "abc", {"price_usd": 990}, "admin")

        flagged = await repos.verified.create(NewVerifiedAnswer("flagged", "A.", axis(3)))
        await repos.verified.flag_recheck(flagged.id, "missing_live_field")
        await repos.verified.create(
            NewVerifiedAnswer("overdue", "A.", axis(4), review_by=date(2027, 1, 8))
        )
        await repos.verified.create(
            NewVerifiedAnswer("due today", "A.", axis(5), review_by=date(2027, 1, 9))
        )
        retired = await repos.verified.create(
            NewVerifiedAnswer("retired", "A.", axis(6), review_by=date(2026, 1, 1))
        )
        await repos.verified.retire(retired.id)

        assert await repos.reports.freshness(date(2027, 1, 9)) == FreshnessCounts(1, 2)

    async def test_insight_reads(self, repos: Repos) -> None:
        small = await group(repos, "small", asks=1, axis_i=1)
        big = await group(repos, "big", asks=4, axis_i=2)
        out = await group(repos, "Mustang?", asks=3, status="out_of_scope", axis_i=3)
        missing = await group(repos, "Vegan food?", asks=2, axis_i=4)
        await repos.review.mark_docs_missing(missing, "Add to the FAQ", at=NOW)
        await repos.review.mark_out_of_scope(out, "Not ours", at=NOW)
        for g, topic in ((big, "prices"), (out, "treks"), (missing, "prices")):
            current = await repos.question_groups.get(g)
            assert current is not None
            await repos.question_groups.edit(
                g, canonical_question=current.canonical_question, embedding=None, topic=topic
            )

        top = await repos.reports.top_groups(2)
        assert [(r.id, r.ask_count, r.topic) for r in top] == [
            (big, 4, "prices"),
            (out, 3, "treks"),
        ]
        unmet = await repos.reports.unmet_demand(10)
        assert [(r.id, r.review_status, r.admin_note) for r in unmet] == [
            (out, "out_of_scope", "Not ours"),
            (missing, "needs_review", "Add to the FAQ"),
        ]
        assert unmet[1].flags == ("docs_missing",)
        assert await repos.reports.topic_counts() == {"prices": 2, "treks": 1, None: 1}
        assert small not in [r.id for r in unmet]


class TestFakeReports(ReportsContract):
    @pytest.fixture
    def repos(self) -> Repos:
        return FakeRepo()


class TestPgReports(ReportsContract):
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
