"""DocumentsRepo contract on the fake and on Postgres (same tests for both)."""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import date

import pytest
from psycopg import AsyncConnection
from psycopg.rows import DictRow

from app.ingest.chunk import PATH_SEPARATOR
from app.repo.db import create_pool
from app.repo.documents import (
    RECHECK_DOCUMENT_RETIRED,
    RECHECK_DOCUMENT_UPDATED,
    DocumentsRepo,
    NewChunk,
    NewDocument,
    PgDocumentsRepo,
)
from tests.fakes import FakeDocumentsRepo, FakeVerifiedAnswer

DIM = 768
AddAnswer = Callable[[FakeVerifiedAnswer], Awaitable[None]]
GetAnswer = Callable[[uuid.UUID], Awaitable[FakeVerifiedAnswer]]


def unit_vector(i: int) -> list[float]:
    values = [0.0] * DIM
    values[i % DIM] = 1.0
    return values


def new_document(slug: str = "abc-trek", content_hash: str = "h1") -> NewDocument:
    return NewDocument(
        slug=slug,
        title="Annapurna Base Camp Trek",
        filename=f"{slug}.md",
        mime="text/markdown",
        effective_date=date(2026, 12, 1),
        valid_until=None,
        content_hash=content_hash,
    )


def new_chunks(n: int) -> list[NewChunk]:
    return [
        NewChunk(
            index=i,
            text=f"chunk {i}",
            heading_path=f"Annapurna Base Camp Trek{PATH_SEPARATOR}Itinerary" if i else None,
            page_from=None,
            page_to=None,
            embedding=unit_vector(i),
        )
        for i in range(n)
    ]


class DocumentsContract:
    """Subclasses provide `repo`, `add_answer` and `get_answer` fixtures."""

    async def test_first_upload_is_version_1(self, repo: DocumentsRepo) -> None:
        stored = await repo.store_version(new_document(), new_chunks(3))
        assert stored.superseded_id is None
        assert stored.rechecked == 0
        doc = stored.document
        assert (doc.slug, doc.version, doc.status, doc.content_hash) == (
            "abc-trek",
            1,
            "active",
            "h1",
        )
        assert doc.effective_date == date(2026, 12, 1)
        assert doc.valid_until is None
        assert await repo.count_chunks(doc.id) == 3
        assert await repo.get_active("abc-trek") == doc

    async def test_get_active_unknown_slug(self, repo: DocumentsRepo) -> None:
        assert await repo.get_active("nope") is None

    async def test_same_slug_creates_new_version(self, repo: DocumentsRepo) -> None:
        first = await repo.store_version(new_document(content_hash="h1"), new_chunks(3))
        second = await repo.store_version(new_document(content_hash="h2"), new_chunks(2))
        assert second.document.version == 2
        assert second.superseded_id == first.document.id
        assert await repo.count_chunks(first.document.id) == 0  # old chunks deleted
        assert await repo.count_chunks(second.document.id) == 2
        assert await repo.get_active("abc-trek") == second.document

        third = await repo.store_version(new_document(content_hash="h3"), new_chunks(1))
        assert third.document.version == 3
        assert third.superseded_id == second.document.id

    async def test_other_slugs_untouched(self, repo: DocumentsRepo) -> None:
        other = await repo.store_version(new_document("permits"), new_chunks(2))
        await repo.store_version(new_document(), new_chunks(1))
        await repo.store_version(new_document(), new_chunks(1))
        assert await repo.get_active("permits") == other.document
        assert await repo.count_chunks(other.document.id) == 2

    async def test_linked_verified_answers_flagged(
        self, repo: DocumentsRepo, add_answer: AddAnswer, get_answer: GetAnswer
    ) -> None:
        v1 = await repo.store_version(new_document(), new_chunks(1))
        other = await repo.store_version(new_document("permits"), new_chunks(1))
        linked = FakeVerifiedAnswer([v1.document.id])
        unlinked = FakeVerifiedAnswer([other.document.id])
        retired = FakeVerifiedAnswer([v1.document.id], status="retired")
        for answer in (linked, unlinked, retired):
            await add_answer(answer)

        v2 = await repo.store_version(new_document(content_hash="h2"), new_chunks(1))
        assert v2.rechecked == 1
        got = await get_answer(linked.id)
        assert (got.needs_recheck, got.recheck_reason) == (True, RECHECK_DOCUMENT_UPDATED)
        assert (await get_answer(unlinked.id)).needs_recheck is False
        assert (await get_answer(retired.id)).needs_recheck is False

        # Still linked to v1 only; v3 replaces v2 but the answer was based on the same document.
        await repo.store_version(new_document(content_hash="h3"), new_chunks(1))
        assert (await get_answer(linked.id)).needs_recheck is True

    async def test_get(self, repo: DocumentsRepo) -> None:
        stored = await repo.store_version(new_document(), new_chunks(1))
        assert await repo.get(stored.document.id) == stored.document
        assert await repo.get(uuid.uuid4()) is None

    async def test_list_shows_newest_version_per_slug(self, repo: DocumentsRepo) -> None:
        assert await repo.list_documents() == []
        await repo.store_version(new_document(), new_chunks(3))
        v2 = await repo.store_version(new_document(content_hash="h2"), new_chunks(2))
        permits = await repo.store_version(new_document("permits"), new_chunks(1))
        await repo.retire(permits.document.id)

        listed = await repo.list_documents()
        assert [(s.document.slug, s.document.version, s.chunks) for s in listed] == [
            ("abc-trek", 2, 2),
            ("permits", 1, 0),
        ]
        assert listed[0].document == v2.document
        assert listed[1].document.status == "retired"
        assert listed[0].uploaded_at.tzinfo is not None

    async def test_retire(
        self, repo: DocumentsRepo, add_answer: AddAnswer, get_answer: GetAnswer
    ) -> None:
        stored = await repo.store_version(new_document(), new_chunks(2))
        other = await repo.store_version(new_document("permits"), new_chunks(1))
        linked = FakeVerifiedAnswer([stored.document.id])
        unlinked = FakeVerifiedAnswer([other.document.id])
        for answer in (linked, unlinked):
            await add_answer(answer)

        result = await repo.retire(stored.document.id)
        assert result is not None
        record, flagged = result
        assert (record.id, record.status, flagged) == (stored.document.id, "retired", 1)
        assert await repo.count_chunks(stored.document.id) == 0
        assert await repo.get_active("abc-trek") is None
        got = await get_answer(linked.id)
        assert (got.needs_recheck, got.recheck_reason) == (True, RECHECK_DOCUMENT_RETIRED)
        assert (await get_answer(unlinked.id)).needs_recheck is False
        assert await repo.count_chunks(other.document.id) == 1

        assert await repo.retire(stored.document.id) is None  # not active any more
        assert await repo.retire(uuid.uuid4()) is None

        again = await repo.store_version(new_document(), new_chunks(1))
        assert (again.document.version, again.superseded_id) == (2, None)

    async def test_superseded_version_isnt_retired(self, repo: DocumentsRepo) -> None:
        v1 = await repo.store_version(new_document(), new_chunks(1))
        await repo.store_version(new_document(content_hash="h2"), new_chunks(1))
        assert await repo.retire(v1.document.id) is None


class TestFakeDocumentsRepo(DocumentsContract):
    @pytest.fixture
    def fake(self) -> FakeDocumentsRepo:
        return FakeDocumentsRepo()

    @pytest.fixture
    def repo(self, fake: FakeDocumentsRepo) -> DocumentsRepo:
        return fake

    @pytest.fixture
    def add_answer(self, fake: FakeDocumentsRepo) -> AddAnswer:
        async def add(answer: FakeVerifiedAnswer) -> None:
            fake.verified_answers.append(answer)

        return add

    @pytest.fixture
    def get_answer(self, fake: FakeDocumentsRepo) -> GetAnswer:
        async def get(answer_id: uuid.UUID) -> FakeVerifiedAnswer:
            return next(a for a in fake.verified_answers if a.id == answer_id)

        return get


class TestPgDocumentsRepo(DocumentsContract):
    @pytest.fixture
    async def repo(
        self, database_url: str, schema: str, db: AsyncConnection[DictRow]
    ) -> AsyncIterator[DocumentsRepo]:
        pool = create_pool(database_url, schema=schema)
        await pool.open()
        try:
            yield PgDocumentsRepo(pool)
        finally:
            await pool.close()

    @pytest.fixture
    def add_answer(self, db: AsyncConnection[DictRow]) -> AddAnswer:
        async def add(answer: FakeVerifiedAnswer) -> None:
            # Raw insert: this test is about document versioning, not the verified answers repo.
            await db.execute(
                "insert into verified_answers (id, question, answer_template, version, status, "
                "embedding, related_document_ids) values (%s, 'q', 'a', 1, %s, %s::vector, %s)",
                (answer.id, answer.status, str(unit_vector(0)), answer.related_document_ids),
            )

        return add

    @pytest.fixture
    def get_answer(self, db: AsyncConnection[DictRow]) -> GetAnswer:
        async def get(answer_id: uuid.UUID) -> FakeVerifiedAnswer:
            cur = await db.execute(
                "select id, related_document_ids, status, needs_recheck, recheck_reason "
                "from verified_answers where id = %s",
                (answer_id,),
            )
            row = await cur.fetchone()
            assert row is not None
            return FakeVerifiedAnswer(**row)

        return get

    async def test_chunk_rows_stored(
        self, repo: DocumentsRepo, db: AsyncConnection[DictRow]
    ) -> None:
        stored = await repo.store_version(new_document(), new_chunks(2))
        cur = await db.execute(
            "select chunk_index, heading_path, tsv::text as tsv from chunks "
            "where document_id = %s order by chunk_index",
            (stored.document.id,),
        )
        rows = await cur.fetchall()
        assert [r["chunk_index"] for r in rows] == [0, 1]
        assert rows[0]["heading_path"] is None
        assert rows[1]["heading_path"].endswith("Itinerary")
        assert "itinerari" in rows[1]["tsv"]  # full-text index includes the heading path
