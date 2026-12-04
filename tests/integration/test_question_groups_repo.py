"""QuestionGroupsRepo contract on the fake and on Postgres (same tests for both)."""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta

import pytest
from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool

from app.repo.db import create_pool
from app.repo.question_groups import (
    LatestAnswer,
    PgQuestionGroupsRepo,
    QuestionGroupsRepo,
    ReviewStatus,
)
from app.repo.verified import NewVerifiedAnswer, PgVerifiedAnswersRepo
from tests.fakes import (
    KATHMANDU,
    FakeQuestionGroup,
    FakeQuestionGroupsRepo,
    FakeVerifiedAnswersRepo,
)

NOW = datetime(2027, 1, 9, 10, 0, tzinfo=KATHMANDU)
AddGroup = Callable[[FakeQuestionGroup], Awaitable[None]]
# Adds an active verified answer linked to the group.
AddVerified = Callable[[uuid.UUID], Awaitable[None]]
DIM = 768


def axis(i: int, j: int | None = None, weight: float = 0.0) -> list[float]:
    """Unit vector along axis i, tilted toward axis j by `weight` (0..1)."""
    v = [0.0] * DIM
    v[i] = 1.0 - weight
    if j is not None:
        v[j] = weight
    norm = sum(x * x for x in v) ** 0.5
    return [x / norm for x in v]


def latest(log_id: int | None = None, **changes: object) -> LatestAnswer:
    fields: dict[str, object] = {
        "log_id": log_id,
        "asked_at": NOW,
        "answer": "It takes 10 days.",
        "confidence": 70,
        "outcome": "fallback",
    }
    fields.update(changes)
    return LatestAnswer(**fields)  # type: ignore[arg-type]


class QuestionGroupsContract:
    """Subclasses provide `repo` and `add_group` fixtures."""

    async def test_only_approved_most_asked_first(
        self, repo: QuestionGroupsRepo, add_group: AddGroup
    ) -> None:
        await add_group(FakeQuestionGroup("Refund policy?", 3, "approved", NOW))
        await add_group(FakeQuestionGroup("K2 treks?", 50, "out_of_scope", NOW))
        await add_group(FakeQuestionGroup("Wifi on the trek?", 40, "needs_review", NOW))
        await add_group(FakeQuestionGroup("ABC length?", 9, "approved", NOW))
        await add_group(FakeQuestionGroup("Old one", 1, "no_action", NOW))
        assert await repo.top_approved_questions(limit=5) == ["ABC length?", "Refund policy?"]

    async def test_ties_most_recent_first_and_limit(
        self, repo: QuestionGroupsRepo, add_group: AddGroup
    ) -> None:
        await add_group(FakeQuestionGroup("older", 2, "approved", NOW - timedelta(days=1)))
        await add_group(FakeQuestionGroup("newer", 2, "approved", NOW))
        await add_group(FakeQuestionGroup("rare", 1, "approved", NOW))
        assert await repo.top_approved_questions(limit=2) == ["newer", "older"]

    async def test_empty(self, repo: QuestionGroupsRepo) -> None:
        assert await repo.top_approved_questions(limit=3) == []
        assert await repo.nearest(axis(0), limit=5) == []
        assert await repo.get(uuid.uuid4()) is None

    async def test_create_and_get(self, repo: QuestionGroupsRepo) -> None:
        group_id = await repo.create("How long is ABC?", axis(0), latest(), "needs_review")
        group = await repo.get(group_id)
        assert group is not None
        assert group.canonical_question == "How long is ABC?"
        assert group.ask_count == 1
        assert group.first_asked == group.last_asked == NOW
        assert group.latest_log_id is None
        assert (group.latest_answer, group.latest_confidence) == ("It takes 10 days.", 70)
        assert group.latest_outcome == "fallback"
        assert not group.latest_answer_stale
        assert group.review_status == "needs_review"
        assert group.flags == ()
        assert group.verified_answer_id is None

    async def test_nearest_most_similar_first(self, repo: QuestionGroupsRepo) -> None:
        far = await repo.create("far", axis(1), latest(), "no_action")
        near = await repo.create("near", axis(0, 1, 0.1), latest(), "needs_review")
        exact = await repo.create("exact", axis(0), latest(), "approved")

        found = await repo.nearest(axis(0), limit=2)

        assert [c.id for c in found] == [exact, near]
        assert [c.canonical_question for c in found] == ["exact", "near"]
        assert [c.review_status for c in found] == ["approved", "needs_review"]
        assert found[0].similarity == pytest.approx(1.0, abs=1e-5)
        assert 0.0 < found[1].similarity < 1.0
        assert far not in [c.id for c in found]

    async def test_nearest_knows_about_active_verified_answers(
        self, repo: QuestionGroupsRepo, add_verified: AddVerified
    ) -> None:
        with_answer = await repo.create("a", axis(0), latest(), "approved")
        without = await repo.create("b", axis(0, 1, 0.2), latest(), "approved")
        await add_verified(with_answer)
        found = {c.id: c.has_active_verified for c in await repo.nearest(axis(0), limit=5)}
        assert found == {with_answer: True, without: False}

    async def test_record_ask(self, repo: QuestionGroupsRepo) -> None:
        group_id = await repo.create("q", axis(0), latest(), "no_action")
        later = NOW + timedelta(hours=1)

        await repo.record_ask(
            group_id,
            latest(answer="New draft", confidence=40, outcome="clarified", asked_at=later),
            seen_status="no_action",
            new_status="needs_review",
        )

        group = await repo.get(group_id)
        assert group is not None
        assert group.ask_count == 2
        assert group.first_asked == NOW
        assert group.last_asked == later
        assert (group.latest_answer, group.latest_confidence) == ("New draft", 40)
        assert group.latest_outcome == "clarified"
        assert group.review_status == "needs_review"

    async def test_record_ask_keeps_a_status_changed_meanwhile(
        self, repo: QuestionGroupsRepo
    ) -> None:
        group_id = await repo.create("q", axis(0), latest(), "approved")
        await repo.record_ask(
            group_id, latest(), seen_status="no_action", new_status="needs_review"
        )
        group = await repo.get(group_id)
        assert group is not None
        assert (group.review_status, group.ask_count) == ("approved", 2)

    async def test_record_ask_never_moves_last_asked_back(self, repo: QuestionGroupsRepo) -> None:
        group_id = await repo.create("q", axis(0), latest(), "no_action")
        earlier = NOW - timedelta(minutes=5)  # a slow background task finishing late
        await repo.record_ask(
            group_id, latest(asked_at=earlier), seen_status="no_action", new_status="no_action"
        )
        group = await repo.get(group_id)
        assert group is not None and group.last_asked == NOW

    async def test_edit_text_embedding_and_topic(self, repo: QuestionGroupsRepo) -> None:
        group_id = await repo.create("abc price", axis(0), latest(), "needs_review")
        other = await repo.create("other", axis(2), latest(), "needs_review")

        edited = await repo.edit(
            group_id, canonical_question="How much is ABC?", embedding=axis(1), topic="prices"
        )
        assert edited is not None
        assert (edited.canonical_question, edited.topic) == ("How much is ABC?", "prices")
        assert (edited.ask_count, edited.review_status) == (1, "needs_review")
        [near] = await repo.nearest(axis(1), limit=1)  # found by the new embedding
        assert near.id == group_id

        kept = await repo.edit(group_id, canonical_question="ABC cost?", embedding=None, topic=None)
        assert kept is not None and (kept.canonical_question, kept.topic) == ("ABC cost?", None)
        [near] = await repo.nearest(axis(1), limit=1)
        assert near.id == group_id
        untouched = await repo.get(other)
        assert untouched is not None and untouched.topic is None
        none = await repo.edit(uuid.uuid4(), canonical_question="x", embedding=None, topic=None)
        assert none is None

    @pytest.mark.parametrize("status", ["no_action", "approved", "out_of_scope"])
    async def test_flag_thumbs_down(self, repo: QuestionGroupsRepo, status: ReviewStatus) -> None:
        group_id = await repo.create("q", axis(0), latest(), status)
        await repo.flag_thumbs_down(group_id)
        await repo.flag_thumbs_down(group_id)  # the flag is added once
        group = await repo.get(group_id)
        assert group is not None
        assert (group.review_status, group.flags) == ("needs_review", ("thumbs_down",))
        assert group.ask_count == 1


class TestFakeQuestionGroupsRepo(QuestionGroupsContract):
    @pytest.fixture
    def fake(self) -> FakeQuestionGroupsRepo:
        return FakeQuestionGroupsRepo(FakeVerifiedAnswersRepo())

    @pytest.fixture
    def add_verified(self, fake: FakeQuestionGroupsRepo) -> AddVerified:
        async def add(group_id: uuid.UUID) -> None:
            assert fake.verified is not None
            await fake.verified.create(NewVerifiedAnswer("q", "a", axis(5), group_id))

        return add

    @pytest.fixture
    def repo(self, fake: FakeQuestionGroupsRepo) -> QuestionGroupsRepo:
        return fake

    @pytest.fixture
    def add_group(self, fake: FakeQuestionGroupsRepo) -> AddGroup:
        async def add(group: FakeQuestionGroup) -> None:
            fake.add(group)

        return add


class TestPgQuestionGroupsRepo(QuestionGroupsContract):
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
    def repo(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> QuestionGroupsRepo:
        return PgQuestionGroupsRepo(pool)

    @pytest.fixture
    def add_verified(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> AddVerified:
        async def add(group_id: uuid.UUID) -> None:
            verified = PgVerifiedAnswersRepo(pool)
            await verified.create(NewVerifiedAnswer("q", "a", axis(5), group_id))

        return add

    @pytest.fixture
    def add_group(self, db: AsyncConnection[DictRow]) -> AddGroup:
        async def add(group: FakeQuestionGroup) -> None:
            # Direct insert: groups with a given ask count and status.
            await db.execute(
                "insert into question_groups (id, canonical_question, embedding, ask_count, "
                "review_status, last_asked) values (%s, %s, %s::vector, %s, %s, %s)",
                (
                    group.id,
                    group.canonical_question,
                    "[" + ",".join(["0.1"] * 768) + "]",
                    group.ask_count,
                    group.review_status,
                    group.last_asked,
                ),
            )

        return add
