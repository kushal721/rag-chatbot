"""QuestionLogRepo contract on the fake and on Postgres (same tests for both)."""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg.rows import DictRow

from app.repo.db import create_pool
from app.repo.question_log import (
    FeedbackTarget,
    NewLogEntry,
    PgQuestionLogRepo,
    QuestionFilter,
    QuestionLogRepo,
)
from tests.fakes import KATHMANDU, FakeLogRow, FakeQuestionLogRepo

NOW = datetime(2027, 1, 9, 10, 0, tzinfo=KATHMANDU)
AddRow = Callable[[FakeLogRow], Awaitable[None]]
MakeGroup = Callable[[], Awaitable[uuid.UUID]]
Stored = Callable[[int], Awaitable[dict[str, Any]]]
STORED = (
    "public_id",
    "created_at",
    "session_id",
    "client_hash",
    "question_masked",
    "outcome",
    "llm_confidence",
    "final_confidence",
    "checks",
    "draft_answer",
    "answer_shown",
    "sources",
    "live_facts_used",
    "fallback_reason",
    "model",
    "latency_ms",
    "group_id",
)


def entry(**changes: Any) -> NewLogEntry:
    fields: dict[str, Any] = {
        "public_id": uuid.uuid4(),
        "created_at": NOW,
        "session_id": "s1",
        "client_hash": "c1",
        "question_masked": "How much is the ABC trek? Mail [email]",
        "outcome": "fallback",
        "llm_confidence": 100,
        "final_confidence": 70,
        "checks": {"llm_reason": "From D1.", "results": [{"name": "SC-3", "passed": False}]},
        "draft_answer": "It costs USD 950.",
        "answer_shown": None,
        "sources": [{"id": "D1", "kind": "document", "similarity": 0.71}],
        "live_facts_used": ["trek_prices:abc:price_usd"],
        "fallback_reason": "low_confidence",
        "model": "groq:test",
        "latency_ms": 2100,
    }
    fields.update(changes)
    return NewLogEntry(**fields)


class QuestionLogContract:
    """Subclasses provide `repo` and `add_row` fixtures."""

    async def test_counts_by_session(self, repo: QuestionLogRepo, add_row: AddRow) -> None:
        await add_row(FakeLogRow(NOW, session_id="s1", client_hash="c1"))
        await add_row(FakeLogRow(NOW, session_id="s1", client_hash="c1"))
        await add_row(FakeLogRow(NOW, session_id="s2", client_hash="c1"))
        since = NOW - timedelta(hours=1)
        assert await repo.count_questions(since=since, session_id="s1") == 2
        assert await repo.count_questions(since=since, client_hash="c1") == 3
        assert await repo.count_questions(since=since, session_id="nobody") == 0

    async def test_since_is_inclusive(self, repo: QuestionLogRepo, add_row: AddRow) -> None:
        await add_row(FakeLogRow(NOW - timedelta(seconds=1), session_id="s1"))
        await add_row(FakeLogRow(NOW, session_id="s1"))
        assert await repo.count_questions(since=NOW, session_id="s1") == 1

    async def test_rate_limited_not_counted(self, repo: QuestionLogRepo, add_row: AddRow) -> None:
        await add_row(FakeLogRow(NOW, outcome="rate_limited", session_id="s1"))
        await add_row(FakeLogRow(NOW, outcome="fallback", session_id="s1"))
        assert await repo.count_questions(since=NOW, session_id="s1") == 1

    async def test_needs_exactly_one_key(self, repo: QuestionLogRepo) -> None:
        with pytest.raises(ValueError, match="exactly one"):
            await repo.count_questions(since=NOW)
        with pytest.raises(ValueError, match="exactly one"):
            await repo.count_questions(since=NOW, session_id="s", client_hash="c")

    async def test_insert_stores_every_field(self, repo: QuestionLogRepo, stored: Stored) -> None:
        e = entry()
        log_id = await repo.insert(e)
        row = await stored(log_id)
        assert row == {
            **{name: getattr(e, name) for name in STORED if name != "group_id"},
            "group_id": None,
            "feedback": None,
        }

    async def test_insert_nulls_and_counting(self, repo: QuestionLogRepo, stored: Stored) -> None:
        e = entry(
            outcome="rate_limited",
            llm_confidence=None,
            final_confidence=None,
            checks=None,
            draft_answer=None,
            sources=[],
            live_facts_used=[],
            model=None,
        )
        first = await repo.insert(e)
        second = await repo.insert(entry(outcome="answered"))
        assert second > first
        row = await stored(first)
        assert (row["checks"], row["llm_confidence"], row["live_facts_used"]) == (None, None, [])
        # the rate_limited row isn't counted, the answered one is
        assert await repo.count_questions(since=NOW, session_id="s1") == 1

    async def test_public_id_is_unique(self, repo: QuestionLogRepo) -> None:
        e = entry()
        await repo.insert(e)
        with pytest.raises(Exception):  # noqa: B017 - unique violation (Pg) / ValueError (fake)
            await repo.insert(entry(public_id=e.public_id))

    async def test_set_group(
        self, repo: QuestionLogRepo, stored: Stored, make_group: MakeGroup
    ) -> None:
        log_id = await repo.insert(entry())
        group_id = await make_group()
        await repo.set_group(log_id, group_id)
        assert (await stored(log_id))["group_id"] == group_id

    async def test_set_feedback_last_vote_wins(
        self, repo: QuestionLogRepo, stored: Stored, make_group: MakeGroup
    ) -> None:
        e = entry(outcome="answered")
        log_id = await repo.insert(e)
        group_id = await make_group()
        await repo.set_group(log_id, group_id)

        assert await repo.set_feedback(e.public_id, -1, since=NOW) == FeedbackTarget(
            log_id, group_id
        )
        assert (await stored(log_id))["feedback"] == -1
        await repo.set_feedback(e.public_id, 1, since=NOW)
        assert (await stored(log_id))["feedback"] == 1

    async def test_set_feedback_only_recent_shown_answers(
        self, repo: QuestionLogRepo, stored: Stored
    ) -> None:
        verified = entry(outcome="verified")
        fallback = entry(outcome="fallback")
        old = entry(outcome="answered", created_at=NOW - timedelta(seconds=1))
        ids = [await repo.insert(x) for x in (verified, fallback, old)]

        target = await repo.set_feedback(verified.public_id, 1, since=NOW)
        assert target == FeedbackTarget(ids[0], None)
        assert await repo.set_feedback(fallback.public_id, 1, since=NOW) is None
        assert await repo.set_feedback(old.public_id, 1, since=NOW) is None
        assert await repo.set_feedback(uuid.uuid4(), 1, since=NOW) is None
        assert [(await stored(i))["feedback"] for i in ids] == [1, None, None]

    async def test_list_questions(self, repo: QuestionLogRepo, make_group: MakeGroup) -> None:
        older = entry(created_at=NOW - timedelta(minutes=5), question_masked="Older ABC question")
        shown = entry(
            outcome="answered",
            session_id="guest-2",
            question_masked="Is the abc trek hard?",
            answer_shown="It's moderate.",
            draft_answer=None,
            fallback_reason=None,
            final_confidence=100,
        )
        same_time = entry(question_masked="Permits?")  # same created_at as `shown`, inserted later
        ids = [await repo.insert(x) for x in (older, shown, same_time)]
        group_id = await make_group()
        await repo.set_group(ids[1], group_id)
        await repo.set_feedback(shown.public_id, -1, since=NOW)

        rows, total = await repo.list_questions(QuestionFilter(), limit=10, offset=0)
        assert total == 3
        assert [r.public_id for r in rows] == [
            same_time.public_id,
            shown.public_id,
            older.public_id,
        ]
        row = rows[1]
        assert (row.session_id, row.question, row.outcome) == (
            "guest-2",
            "Is the abc trek hard?",
            "answered",
        )
        assert (row.answer_shown, row.draft_answer, row.final_confidence) == (
            "It's moderate.",
            None,
            100,
        )
        assert (row.llm_confidence, row.group_id, row.feedback) == (100, group_id, -1)
        assert rows[0].draft_answer == "It costs USD 950." and rows[0].group_id is None

        page, total = await repo.list_questions(QuestionFilter(), limit=1, offset=1)
        assert ([r.public_id for r in page], total) == ([shown.public_id], 3)
        assert await repo.list_questions(QuestionFilter(), limit=10, offset=5) == ([], 3)

        async def find(where: QuestionFilter) -> list[uuid.UUID]:
            rows, total = await repo.list_questions(where, limit=10, offset=0)
            assert total == len(rows)
            return [r.public_id for r in rows]

        assert await find(QuestionFilter(outcome="answered")) == [shown.public_id]
        assert await find(QuestionFilter(session_id="s1")) == [
            same_time.public_id,
            older.public_id,
        ]
        assert await find(QuestionFilter(text="ABC")) == [shown.public_id, older.public_id]
        assert await find(QuestionFilter(text="abc", session_id="s1")) == [older.public_id]
        assert await find(QuestionFilter(text="100%_")) == []  # no wildcards
        assert await find(QuestionFilter(outcome="error")) == []


class TestFakeQuestionLogRepo(QuestionLogContract):
    @pytest.fixture
    def fake(self) -> FakeQuestionLogRepo:
        return FakeQuestionLogRepo()

    @pytest.fixture
    def repo(self, fake: FakeQuestionLogRepo) -> QuestionLogRepo:
        return fake

    @pytest.fixture
    def add_row(self, fake: FakeQuestionLogRepo) -> AddRow:
        async def add(row: FakeLogRow) -> None:
            fake.add(row)

        return add

    @pytest.fixture
    def stored(self, fake: FakeQuestionLogRepo) -> Stored:
        async def read(log_id: int) -> dict[str, Any]:
            e = fake.entries[log_id]
            row = {name: getattr(e, name) for name in STORED if name != "group_id"}
            return {
                **row,
                "group_id": fake.group_ids.get(log_id),
                "feedback": fake.feedback.get(log_id),
            }

        return read

    @pytest.fixture
    def make_group(self) -> MakeGroup:
        async def make() -> uuid.UUID:
            return uuid.uuid4()

        return make


class TestPgQuestionLogRepo(QuestionLogContract):
    @pytest.fixture
    async def repo(
        self, database_url: str, schema: str, db: AsyncConnection[DictRow]
    ) -> AsyncIterator[QuestionLogRepo]:
        pool = create_pool(database_url, schema=schema)
        await pool.open()
        try:
            yield PgQuestionLogRepo(pool)
        finally:
            await pool.close()

    @pytest.fixture
    def add_row(self, db: AsyncConnection[DictRow]) -> AddRow:
        async def add(row: FakeLogRow) -> None:
            # Only the columns the limits read.
            await db.execute(
                "insert into question_log (question_masked, outcome, session_id, client_hash, "
                "created_at) values ('q', %s, %s, %s, %s)",
                (row.outcome, row.session_id, row.client_hash, row.created_at),
            )

        return add

    @pytest.fixture
    def stored(self, db: AsyncConnection[DictRow]) -> Stored:
        async def read(log_id: int) -> dict[str, Any]:
            cur = await db.execute(
                "select public_id, created_at, session_id, client_hash, question_masked, outcome, "
                "llm_confidence, final_confidence, checks, draft_answer, answer_shown, sources, "
                "live_facts_used, fallback_reason, model, latency_ms, group_id, feedback "
                "from question_log where id = %s",
                (log_id,),
            )
            row = await cur.fetchone()
            assert row is not None
            return dict(row)

        return read

    @pytest.fixture
    def make_group(self, db: AsyncConnection[DictRow]) -> MakeGroup:
        async def make() -> uuid.UUID:
            cur = await db.execute(
                "insert into question_groups (canonical_question, embedding, review_status) "
                "values ('q', %s::vector, 'needs_review') returning id",
                ("[" + ",".join(["0.1"] * 768) + "]",),
            )
            row = await cur.fetchone()
            assert row is not None
            group_id: uuid.UUID = row["id"]
            return group_id

        return make
