"""ReviewRepo contract on the fake and on Postgres (same tests for both)."""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool

from app.repo import Repos, postgres_repos
from app.repo.db import create_pool
from app.repo.question_groups import LatestAnswer, ReviewStatus
from app.repo.question_log import NewLogEntry
from app.repo.review import AlreadyApprovedError, NewEvalCase
from app.repo.verified import NewVerifiedAnswer, NotActiveError, Revision
from tests.fakes import KATHMANDU, FakeRepo

NOW = datetime(2027, 1, 9, 10, 0, tzinfo=KATHMANDU)
DIM = 768
EvalCases = Callable[[], Awaitable[list[tuple[str, str, list[Any], uuid.UUID]]]]
# (verified_answer_id, question, live_checks, active) per eval case
EvalState = Callable[[], Awaitable[list[tuple[uuid.UUID, str, list[Any], bool]]]]


def axis(i: int) -> list[float]:
    v = [0.0] * DIM
    v[i] = 1.0
    return v


async def log(
    repos: Repos, question: str, at: datetime, *, confidence: int = 40, draft: str | None = "D"
) -> tuple[int, LatestAnswer]:
    log_id = await repos.question_log.insert(
        NewLogEntry(
            public_id=uuid.uuid4(),
            created_at=at,
            session_id="s",
            client_hash="c",
            question_masked=question,
            outcome="fallback" if confidence < 100 else "answered",
            llm_confidence=100,
            final_confidence=confidence,
            checks={"llm_reason": "why", "results": [{"name": "SC-3", "passed": False}]},
            draft_answer=draft,
            answer_shown=None,
            sources=[{"id": "D1", "kind": "document", "title": "Doc"}],
            live_facts_used=["trek_prices:abc:price_usd"],
            fallback_reason="low_confidence" if confidence < 100 else None,
            model="fake:fake",
            latency_ms=3,
        )
    )
    return log_id, LatestAnswer(log_id, at, draft, confidence, "fallback")


async def group(
    repos: Repos,
    question: str,
    *,
    asks: int = 1,
    confidence: int = 40,
    status: ReviewStatus = "needs_review",
    at: datetime = NOW,
    axis_i: int = 0,
) -> uuid.UUID:
    log_id, latest = await log(repos, f"{question} #1", at, confidence=confidence)
    group_id = await repos.question_groups.create(question, axis(axis_i), latest, status)
    await repos.question_log.set_group(log_id, group_id)
    for i in range(1, asks):
        log_id, latest = await log(
            repos, f"{question} #{i + 1}", at + timedelta(minutes=i), confidence=confidence
        )
        await repos.question_groups.record_ask(
            group_id, latest, seen_status=status, new_status=status
        )
        await repos.question_log.set_group(log_id, group_id)
    return group_id


def answer(question: str = "Q?", template: str = "A.") -> NewVerifiedAnswer:
    return NewVerifiedAnswer(question, template, ())


CASE = NewEvalCase("Q?", [{"dataset": "trek_prices", "key": "abc", "field": "price_usd"}])


class ReviewContract:
    """Subclasses provide `repos` and `eval_cases` fixtures."""

    async def test_unanswered_order_filter_and_pages(self, repos: Repos) -> None:
        few = await group(repos, "few", asks=1)
        many = await group(repos, "many", asks=3)
        tie_old = await group(repos, "tie old", asks=2, at=NOW - timedelta(days=1))
        tie_new = await group(repos, "tie new", asks=2)
        await group(repos, "answered", asks=9, confidence=100)
        await group(repos, "approved", asks=9, status="approved")
        await group(repos, "out", asks=9, status="out_of_scope")

        items, total = await repos.review.groups("unanswered", limit=10, offset=0)
        assert [i.id for i in items] == [many, tie_new, tie_old, few]
        assert total == 4
        assert items[0].ask_count == 3
        assert items[0].fallback_reason == "low_confidence"
        assert items[0].latest_confidence == 40

        page, total = await repos.review.groups("unanswered", limit=3, offset=3)
        assert ([i.id for i in page], total) == ([few], 4)
        assert await repos.review.groups("unanswered", limit=3, offset=9) == ([], 4)

    async def test_thumbs_down_newest_first(self, repos: Repos) -> None:
        old = await group(repos, "old", asks=5, at=NOW - timedelta(days=2))
        new = await group(repos, "new", confidence=100)
        await group(repos, "plain")
        for g in (old, new):
            await repos.question_groups.flag_thumbs_down(g)
        items, total = await repos.review.groups("thumbs_down", limit=10, offset=0)
        assert ([i.id for i in items], total) == ([new, old], 2)
        assert items[0].flags == ("thumbs_down",)

    async def test_recheck(self, repos: Repos) -> None:
        flagged = await repos.verified.create(NewVerifiedAnswer("flagged", "A.", axis(0)))
        await repos.verified.flag_recheck(flagged.id, "missing_live_field")
        overdue = await repos.verified.create(
            NewVerifiedAnswer("overdue", "A.", axis(1), review_by=date(2027, 1, 8))
        )
        await repos.verified.create(
            NewVerifiedAnswer("due today", "A.", axis(2), review_by=date(2027, 1, 9))
        )
        old = await repos.verified.create(
            NewVerifiedAnswer("v1", "A.", axis(3), review_by=date(2026, 1, 1))
        )
        await repos.verified.new_version(old.id, NewVerifiedAnswer("v2", "B.", axis(3)))

        items, total = await repos.review.recheck(today=date(2027, 1, 9), limit=10, offset=0)
        assert [(i.verified_answer_id, i.needs_recheck) for i in items] == [
            (flagged.id, True),
            (overdue.id, False),
        ]
        assert total == 2
        assert items[0].recheck_reason == "missing_live_field"
        assert items[1].review_by == date(2027, 1, 8)
        assert await repos.review.recheck(today=date(2027, 1, 9), limit=10, offset=5) == ([], 2)

    async def test_group_detail(self, repos: Repos) -> None:
        group_id = await group(repos, "How much?", asks=3)
        detail = await repos.review.group_detail(group_id, recent=2)
        assert detail is not None
        assert detail.group.ask_count == 3
        assert detail.latest is not None
        assert detail.latest.draft_answer == "D"
        assert detail.latest.checks == {
            "llm_reason": "why",
            "results": [{"name": "SC-3", "passed": False}],
        }
        assert detail.latest.sources == [{"id": "D1", "kind": "document", "title": "Doc"}]
        assert detail.latest.live_facts_used == ("trek_prices:abc:price_usd",)
        assert [q.question for q in detail.recent] == ["How much? #3", "How much? #2"]
        assert await repos.review.group_detail(uuid.uuid4(), recent=2) is None

    async def test_approve(self, repos: Repos, eval_cases: EvalCases) -> None:
        group_id = await group(repos, "How much?", axis_i=7)
        await repos.question_groups.flag_thumbs_down(group_id)
        await repos.review.mark_docs_missing(group_id, "note", at=NOW)

        verified_id = await repos.review.approve(
            group_id,
            NewVerifiedAnswer(
                "How much?",
                "{trek_prices.price_usd:abc|usd}.",
                (),
                review_by=date(2027, 6, 1),
                approved_by="admin",
            ),
            NewEvalCase("How much?", CASE.live_checks),
            edited=True,
            at=NOW,
        )
        assert verified_id is not None
        stored = await repos.verified.get(verified_id)
        assert stored is not None
        assert (stored.version, stored.status, stored.group_id) == (1, "active", group_id)
        assert stored.answer_template == "{trek_prices.price_usd:abc|usd}."
        assert stored.review_by == date(2027, 6, 1)
        assert stored.approved_by == "admin"
        # The group's embedding: the verified answer is found by the canonical question.
        [match] = await repos.verified.search(axis(7), today=date(2027, 1, 9), limit=1)
        assert match.answer.id == verified_id
        assert match.similarity == pytest.approx(1.0)

        g = await repos.question_groups.get(group_id)
        assert g is not None
        assert (g.review_status, g.verified_answer_id, g.flags) == ("approved", verified_id, ())
        assert await eval_cases() == [
            ("How much?", "verified", list(CASE.live_checks), verified_id)
        ]

        with pytest.raises(AlreadyApprovedError):
            await repos.review.approve(group_id, answer(), CASE, edited=False, at=NOW)
        assert (
            await repos.review.approve(uuid.uuid4(), answer(), CASE, edited=False, at=NOW) is None
        )

    async def test_out_of_scope(self, repos: Repos) -> None:
        group_id = await group(repos, "K2?")
        await repos.question_groups.flag_thumbs_down(group_id)
        await repos.review.mark_docs_missing(group_id, "first", at=NOW)
        assert await repos.review.mark_out_of_scope(group_id, None, at=NOW)
        g = await repos.question_groups.get(group_id)
        assert g is not None
        assert (g.review_status, g.admin_note, g.flags) == ("out_of_scope", None, ("docs_missing",))
        assert not await repos.review.mark_out_of_scope(uuid.uuid4(), "x", at=NOW)

    async def test_docs_missing(self, repos: Repos) -> None:
        group_id = await group(repos, "Drone?", status="no_action")
        await repos.question_groups.flag_thumbs_down(group_id)
        assert await repos.review.mark_docs_missing(group_id, "Add a drone policy.", at=NOW)
        assert await repos.review.mark_docs_missing(group_id, "Still missing.", at=NOW)
        g = await repos.question_groups.get(group_id)
        assert g is not None
        assert (g.review_status, g.admin_note, g.flags) == (
            "needs_review",
            "Still missing.",
            ("docs_missing",),
        )
        assert not await repos.review.mark_docs_missing(uuid.uuid4(), "x", at=NOW)

    # --- Verified answers management (#23) ---------------------------------------------------

    async def _approved(self, repos: Repos, axis_i: int = 7) -> tuple[uuid.UUID, uuid.UUID]:
        group_id = await group(repos, f"Q{axis_i}?", axis_i=axis_i)
        verified_id = await repos.review.approve(
            group_id,
            NewVerifiedAnswer(
                f"Q{axis_i}?", "Old.", (), review_by=date(2027, 6, 1), approved_by="admin"
            ),
            CASE,
            edited=False,
            at=NOW,
        )
        assert verified_id is not None
        return group_id, verified_id

    async def test_list_answers(self, repos: Repos) -> None:
        _, a = await self._approved(repos, 1)
        _, b = await self._approved(repos, 2)
        await repos.verified.flag_recheck(a, "document_updated")
        await repos.verified.revise(b, Revision("Q2?", "New.", None, None, []))

        active, total = await repos.verified.list_answers("active", limit=10, offset=0)
        assert total == 2
        assert active[0].id == a  # needs re-check first
        superseded, total = await repos.verified.list_answers("superseded", limit=10, offset=0)
        assert ([x.id for x in superseded], total) == ([b], 1)
        everything, total = await repos.verified.list_answers(None, limit=1, offset=0)
        assert (len(everything), total) == (1, 3)
        assert await repos.verified.list_answers("retired", limit=10, offset=0) == ([], 0)
        assert await repos.verified.list_answers(None, limit=10, offset=10) == ([], 3)

    async def test_revise(self, repos: Repos, eval_state: EvalState) -> None:
        group_id, v1 = await self._approved(repos)
        await repos.verified.flag_recheck(v1, "document_updated")
        checks = [{"dataset": "trek_prices", "key": "abc", "field": "days"}]
        v2 = await repos.verified.revise(
            v1, Revision("Q7 reworded?", "New.", date(2027, 9, 1), None, checks, "admin")
        )
        assert (v2.version, v2.status, v2.supersedes_id, v2.group_id) == (2, "active", v1, group_id)
        assert (v2.question, v2.answer_template, v2.review_by) == (
            "Q7 reworded?",
            "New.",
            date(2027, 9, 1),
        )
        assert not v2.needs_recheck
        old = await repos.verified.get(v1)
        assert old is not None
        assert (old.status, old.answer_template) == ("superseded", "Old.")
        # Embedding kept: still found by the group's question vector.
        [match] = await repos.verified.search(axis(7), today=date(2027, 1, 9), limit=1)
        assert match.answer.id == v2.id
        g = await repos.question_groups.get(group_id)
        assert g is not None and g.verified_answer_id == v2.id
        assert await eval_state() == [(v2.id, "Q7 reworded?", checks, True)]
        with pytest.raises(NotActiveError):
            await repos.verified.revise(v1, Revision("x", "y", None, None, []))

    async def test_revise_with_a_new_embedding(self, repos: Repos) -> None:
        _, v1 = await self._approved(repos)
        v2 = await repos.verified.revise(v1, Revision("Other?", "A.", None, axis(9), []))
        [match] = await repos.verified.search(axis(9), today=date(2027, 1, 9), limit=1)
        assert match.answer.id == v2.id
        assert match.similarity == pytest.approx(1.0)

    async def test_retire(self, repos: Repos, eval_state: EvalState) -> None:
        group_id, v1 = await self._approved(repos)
        retired = await repos.verified.retire(v1)
        assert retired.status == "retired"
        g = await repos.question_groups.get(group_id)
        assert g is not None and g.review_status == "needs_review"
        assert [active for *_, active in await eval_state()] == [False]
        assert await repos.verified.search(axis(7), today=date(2027, 1, 9), limit=1) == []
        with pytest.raises(NotActiveError):
            await repos.verified.retire(v1)
        with pytest.raises(NotActiveError):
            await repos.verified.retire(uuid.uuid4())

    async def test_retire_leaves_other_statuses(self, repos: Repos) -> None:
        group_id, v1 = await self._approved(repos)
        await repos.review.mark_out_of_scope(group_id, None, at=NOW)
        await repos.verified.retire(v1)
        g = await repos.question_groups.get(group_id)
        assert g is not None and g.review_status == "out_of_scope"

    async def test_mark_rechecked(self, repos: Repos) -> None:
        _, v1 = await self._approved(repos)
        await repos.verified.flag_recheck(v1, "missing_live_field")
        done = await repos.verified.mark_rechecked(v1, review_by=date(2027, 12, 1))
        assert (done.needs_recheck, done.recheck_reason, done.review_by, done.version) == (
            False,
            None,
            date(2027, 12, 1),
            1,
        )
        cleared = await repos.verified.mark_rechecked(v1, review_by=None)
        assert cleared.review_by is None
        await repos.verified.retire(v1)
        with pytest.raises(NotActiveError):
            await repos.verified.mark_rechecked(v1, review_by=None)


class TestFakeReviewRepo(ReviewContract):
    @pytest.fixture
    def fake(self) -> FakeRepo:
        return FakeRepo()

    @pytest.fixture
    def repos(self, fake: FakeRepo) -> Repos:
        return fake

    @pytest.fixture
    def eval_cases(self, fake: FakeRepo) -> EvalCases:
        async def read() -> list[tuple[str, str, list[Any], uuid.UUID]]:
            return [
                (c.question, c.category, c.live_checks, c.verified_answer_id)
                for c in fake.review.eval_cases
            ]

        return read

    @pytest.fixture
    def eval_state(self, fake: FakeRepo) -> EvalState:
        async def read() -> list[tuple[uuid.UUID, str, list[Any], bool]]:
            return [
                (c.verified_answer_id, c.question, c.live_checks, c.active)
                for c in fake.review.eval_cases
            ]

        return read


class TestPgReviewRepo(ReviewContract):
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

    @pytest.fixture
    def eval_cases(self, db: AsyncConnection[DictRow]) -> EvalCases:
        async def read() -> list[tuple[str, str, list[Any], uuid.UUID]]:
            cur = await db.execute(
                "select question, category, live_checks, verified_answer_id, origin,"
                " expected_outcome from eval_cases order by created_at"
            )
            rows = await cur.fetchall()
            assert all(
                (r["origin"], r["expected_outcome"]) == ("verified_answer", "answer") for r in rows
            )
            return [
                (r["question"], r["category"], r["live_checks"], r["verified_answer_id"])
                for r in rows
            ]

        return read

    @pytest.fixture
    def eval_state(self, db: AsyncConnection[DictRow]) -> EvalState:
        async def read() -> list[tuple[uuid.UUID, str, list[Any], bool]]:
            cur = await db.execute(
                "select verified_answer_id, question, live_checks, active"
                " from eval_cases order by created_at"
            )
            return [
                (r["verified_answer_id"], r["question"], r["live_checks"], r["active"])
                for r in await cur.fetchall()
            ]

        return read
