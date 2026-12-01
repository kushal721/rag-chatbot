"""RetrievalRepo contract on the fake and on Postgres (same tests for both)."""

import math
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date

import pytest
from psycopg import AsyncConnection
from psycopg.rows import DictRow

from app.ingest.chunk import PATH_SEPARATOR
from app.repo.db import create_pool
from app.repo.documents import DocumentsRepo, NewChunk, NewDocument, PgDocumentsRepo
from app.repo.retrieval import PgRetrievalRepo, RetrievalRepo
from tests.fakes import FakeDocumentsRepo, FakeRetrievalRepo

DIM = 768
TODAY = date(2027, 1, 9)


def vec(*weights: float) -> list[float]:
    """Unit vector with the given weights on the first axes."""
    values = [0.0] * DIM
    values[: len(weights)] = weights
    norm = math.sqrt(sum(w * w for w in weights))
    return [v / norm for v in values]


@dataclass(frozen=True)
class Store:
    documents: DocumentsRepo
    retrieval: RetrievalRepo


async def add_doc(
    store: Store,
    slug: str,
    texts: list[tuple[str, list[float]]],
    valid_until: date | None = None,
) -> None:
    await store.documents.store_version(
        NewDocument(
            slug, slug.title(), f"{slug}.md", "text/markdown", date(2026, 12, 1), valid_until, None
        ),
        [
            NewChunk(
                i, text, f"{slug.title()}{PATH_SEPARATOR}Section" if i else None, None, None, emb
            )
            for i, (text, emb) in enumerate(texts)
        ],
    )


class RetrievalContract:
    """Subclasses provide a `store` fixture."""

    async def test_vector_search_orders_by_similarity(self, store: Store) -> None:
        await add_doc(store, "abc-trek", [("Annapurna altitude", vec(1, 0)), ("Lodges", vec(0, 1))])
        await add_doc(store, "permits", [("Permits needed", vec(1, 1))])
        hits = await store.retrieval.vector_search(vec(1, 0.1), today=TODAY, limit=10)
        assert [h.text for h in hits] == ["Annapurna altitude", "Permits needed", "Lodges"]
        assert hits[0].similarity == pytest.approx(0.995, abs=0.001)
        assert hits[0].slug == "abc-trek" and hits[0].title == "Abc-Trek"
        assert hits[0].chunk_index == 0 and hits[0].heading_path is None

    async def test_limit(self, store: Store) -> None:
        await add_doc(store, "faq", [(f"answer {i}", vec(1, i)) for i in range(5)])
        assert len(await store.retrieval.vector_search(vec(1), today=TODAY, limit=3)) == 3
        assert len(await store.retrieval.text_search("answer", vec(1), today=TODAY, limit=2)) == 2

    async def test_excludes_expired_and_superseded(self, store: Store) -> None:
        await add_doc(store, "old-policy", [("refund old", vec(1))], valid_until=date(2025, 12, 31))
        await add_doc(store, "last-day", [("refund last day", vec(1))], valid_until=TODAY)
        await add_doc(store, "policy", [("refund v1", vec(1))])
        await add_doc(store, "policy", [("refund v2", vec(1))])
        vector = await store.retrieval.vector_search(vec(1), today=TODAY, limit=10)
        text = await store.retrieval.text_search("refund", vec(1), today=TODAY, limit=10)
        for hits in (vector, text):
            assert sorted(h.text for h in hits) == ["refund last day", "refund v2"]

    async def test_text_search_matches_any_term(self, store: Store) -> None:
        await add_doc(
            store,
            "faq",
            [
                ("Wifi is available in most teahouses", vec(1, 0)),
                ("Charging costs extra in teahouses and wifi too", vec(0, 1)),
                ("Tipping your guide", vec(1, 1)),
            ],
        )
        hits = await store.retrieval.text_search(
            "Is there wifi and charging?", vec(1, 0), today=TODAY, limit=10
        )
        assert [h.text for h in hits] == [
            "Charging costs extra in teahouses and wifi too",  # both terms rank first
            "Wifi is available in most teahouses",
        ]
        assert hits[1].similarity == pytest.approx(1.0)

    async def test_text_search_no_match(self, store: Store) -> None:
        await add_doc(store, "faq", [("Tipping your guide", vec(1))])
        assert await store.retrieval.text_search("helicopter", vec(1), today=TODAY, limit=5) == []
        assert await store.retrieval.text_search("the and of", vec(1), today=TODAY, limit=5) == []


class TestFakeRetrievalRepo(RetrievalContract):
    @pytest.fixture
    def store(self) -> Store:
        documents = FakeDocumentsRepo()
        return Store(documents, FakeRetrievalRepo(documents))


class TestPgRetrievalRepo(RetrievalContract):
    @pytest.fixture
    async def store(
        self, database_url: str, schema: str, db: AsyncConnection[DictRow]
    ) -> AsyncIterator[Store]:
        pool = create_pool(database_url, schema=schema)
        await pool.open()
        try:
            yield Store(PgDocumentsRepo(pool), PgRetrievalRepo(pool))
        finally:
            await pool.close()

    async def test_text_search_stems_and_uses_heading(self, store: Store) -> None:
        await add_doc(store, "packing-list", [("intro", vec(1)), ("Down jackets", vec(1))])
        hits = await store.retrieval.text_search("sections", vec(1), today=TODAY, limit=5)
        assert [h.text for h in hits] == ["Down jackets"]  # heading path "... Section"
