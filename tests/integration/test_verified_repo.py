"""VerifiedAnswersRepo contract on the fake and on Postgres (same tests for both)."""

import math
import uuid
from collections.abc import AsyncIterator
from datetime import date

import pytest
from psycopg import AsyncConnection
from psycopg.rows import DictRow

from app.repo.db import create_pool
from app.repo.verified import (
    RECHECK_MISSING_LIVE_FIELD,
    NewVerifiedAnswer,
    NotActiveError,
    PgVerifiedAnswersRepo,
    VerifiedAnswersRepo,
)
from tests.fakes import FakeVerifiedAnswersRepo

DIM = 768
TODAY = date(2027, 1, 9)


def vector(similarity_to_axis0: float) -> list[float]:
    """A unit vector whose cosine similarity to the first axis is the given value."""
    values = [0.0] * DIM
    values[0] = similarity_to_axis0
    values[1] = math.sqrt(1 - similarity_to_axis0**2)
    return values


QUERY = vector(1.0)


def new(
    question: str = "How much is the ABC trek?",
    sim: float = 1.0,
    *,
    related_document_ids: tuple[uuid.UUID, ...] = (),
    review_by: date | None = None,
    approved_by: str | None = None,
) -> NewVerifiedAnswer:
    return NewVerifiedAnswer(
        question=question,
        answer_template="It costs {trek_prices.price_usd:abc|usd}.",
        embedding=vector(sim),
        related_document_ids=related_document_ids,
        review_by=review_by,
        approved_by=approved_by,
    )


class VerifiedContract:
    """Subclasses provide a `repo` fixture."""

    async def test_create_and_get(self, repo: VerifiedAnswersRepo) -> None:
        doc_id = uuid.uuid4()
        created = await repo.create(
            new(related_document_ids=(doc_id,), review_by=date(2027, 6, 1), approved_by="admin")
        )
        assert (created.version, created.status, created.supersedes_id) == (1, "active", None)
        assert created.related_document_ids == (doc_id,)
        assert (created.review_by, created.approved_by) == (date(2027, 6, 1), "admin")
        assert created.needs_recheck is False
        assert created.approved_at.tzinfo is not None
        assert await repo.get(created.id) == created
        assert await repo.get(uuid.uuid4()) is None

    async def test_search_most_similar_first(self, repo: VerifiedAnswersRepo) -> None:
        far = await repo.create(new("far", 0.5))
        near = await repo.create(new("near", 0.9))
        matches = await repo.search(QUERY, today=TODAY, limit=5)
        assert [m.answer.id for m in matches] == [near.id, far.id]
        assert matches[0].similarity == pytest.approx(0.9, abs=1e-4)
        assert len(await repo.search(QUERY, today=TODAY, limit=1)) == 1

    async def test_search_skips_inactive_and_past_review(self, repo: VerifiedAnswersRepo) -> None:
        old = await repo.create(new("v1"))
        await repo.new_version(old.id, new("v2"))
        await repo.create(new("due yesterday", review_by=date(2027, 1, 8)))
        due_today = await repo.create(new("due today", review_by=TODAY))
        questions = {m.answer.question for m in await repo.search(QUERY, today=TODAY, limit=10)}
        assert questions == {"v2", due_today.question}

    async def test_new_version_supersedes(self, repo: VerifiedAnswersRepo) -> None:
        v1 = await repo.create(new("v1"))
        v2 = await repo.new_version(v1.id, new("v2"))
        v3 = await repo.new_version(v2.id, new("v3"))
        assert (v2.version, v2.supersedes_id, v3.version, v3.supersedes_id) == (2, v1.id, 3, v2.id)
        old = await repo.get(v1.id)
        assert old is not None and old.status == "superseded"
        assert old.answer_template == v1.answer_template  # never overwritten
        for member in (v1, v2, v3):
            assert [a.id for a in await repo.history(member.id)] == [v1.id, v2.id, v3.id]
        assert [a.status for a in await repo.history(v3.id)] == [
            "superseded",
            "superseded",
            "active",
        ]

    async def test_new_version_of_superseded_rejected(self, repo: VerifiedAnswersRepo) -> None:
        v1 = await repo.create(new("v1"))
        await repo.new_version(v1.id, new("v2"))
        with pytest.raises(NotActiveError):
            await repo.new_version(v1.id, new("v2 again"))
        with pytest.raises(NotActiveError):
            await repo.new_version(uuid.uuid4(), new("nothing"))

    async def test_flag_recheck(self, repo: VerifiedAnswersRepo) -> None:
        answer = await repo.create(new())
        await repo.flag_recheck(answer.id, RECHECK_MISSING_LIVE_FIELD)
        flagged = await repo.get(answer.id)
        assert flagged is not None
        assert (flagged.needs_recheck, flagged.recheck_reason) == (True, "missing_live_field")
        # Still searchable: the pipeline skips unresolved placeholders itself.
        assert len(await repo.search(QUERY, today=TODAY, limit=5)) == 1

    async def test_history_of_unknown_id(self, repo: VerifiedAnswersRepo) -> None:
        assert await repo.history(uuid.uuid4()) == []


class TestFakeVerifiedAnswersRepo(VerifiedContract):
    @pytest.fixture
    def repo(self) -> VerifiedAnswersRepo:
        return FakeVerifiedAnswersRepo()


class TestPgVerifiedAnswersRepo(VerifiedContract):
    @pytest.fixture
    async def repo(
        self, database_url: str, schema: str, db: AsyncConnection[DictRow]
    ) -> AsyncIterator[VerifiedAnswersRepo]:
        pool = create_pool(database_url, schema=schema)
        await pool.open()
        try:
            yield PgVerifiedAnswersRepo(pool)
        finally:
            await pool.close()
