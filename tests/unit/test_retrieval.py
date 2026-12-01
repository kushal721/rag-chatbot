"""Hybrid retrieval: RRF fusion (pure) and retrieve_documents with fakes."""

import uuid
from datetime import date

import pytest

from app.ingest.index import ingest_document
from app.pipeline.retrieval import RRF_K, fuse, retrieve_documents
from app.repo.retrieval import ChunkHit
from tests.fakes import FakeEmbedder, FakeRepo

DOC = uuid.uuid4()
TODAY = date(2027, 1, 9)


def hit(chunk_id: int, similarity: float = 0.5) -> ChunkHit:
    return ChunkHit(
        chunk_id, DOC, "faq", "FAQ", chunk_id, None, f"text {chunk_id}", None, None, similarity
    )


def ids(fused: list[tuple[ChunkHit, float]]) -> list[int]:
    return [h.chunk_id for h, _ in fused]


def test_fuse_scores_are_reciprocal_ranks() -> None:
    fused = fuse([[hit(1), hit(2)], [hit(2), hit(3)]], top_k=10)
    scores = {h.chunk_id: s for h, s in fused}
    assert scores[2] == pytest.approx(1 / (RRF_K + 2) + 1 / (RRF_K + 1))
    assert scores[1] == pytest.approx(1 / (RRF_K + 1))
    assert scores[3] == pytest.approx(1 / (RRF_K + 2))
    assert ids(fused) == [2, 1, 3]  # in both lists beats first in one


def test_fuse_top_k() -> None:
    assert ids(fuse([[hit(i) for i in range(1, 10)]], top_k=3)) == [1, 2, 3]


def test_fuse_tie_breaks_on_similarity_then_id() -> None:
    # 5 and 7 are both rank 1 in one list: equal scores.
    assert ids(fuse([[hit(5, 0.6)], [hit(7, 0.8)]], top_k=5)) == [7, 5]
    assert ids(fuse([[hit(9, 0.7)], [hit(4, 0.7)]], top_k=5)) == [4, 9]


def test_fuse_ignores_repeats_within_a_ranking() -> None:
    fused = fuse([[hit(1), hit(1), hit(2)]], top_k=5)
    assert ids(fused) == [1, 2]
    assert fused[1][1] == pytest.approx(1 / (RRF_K + 3))


def test_fuse_empty_and_invalid() -> None:
    assert fuse([[], []], top_k=3) == []
    with pytest.raises(ValueError, match="top_k"):
        fuse([[hit(1)]], top_k=0)


async def _repo_with(*docs: tuple[str, str, str | None]) -> tuple[FakeRepo, FakeEmbedder]:
    repo, embedder = FakeRepo(), FakeEmbedder()
    for slug, body, valid_until in docs:
        data = (
            f"---\nslug: {slug}\ntitle: {slug}\neffective_date: 2025-01-01\n"
            f"valid_until: {valid_until or ''}\n---\n# {slug}\n\n{body}\n"
        ).encode()
        await ingest_document(
            f"{slug}.md", data, documents=repo.documents, embedder=embedder, max_bytes=10**6
        )
    return repo, embedder


async def test_retrieve_documents_labels_sources_in_order() -> None:
    repo, embedder = await _repo_with(
        ("faq", "Wifi is available in most teahouses on the trail.", None),
        ("packing", "Bring a down jacket and a head torch.", None),
        ("old-policy", "Wifi refunds were possible in 2025.", "2025-12-31"),
    )
    question = "Is there wifi in teahouses?"
    result = await retrieve_documents(
        question,
        embedder.vector(question),
        repo=repo.retrieval,
        today=TODAY,
        candidates=20,
        top_k=2,
    )
    assert [s.id for s in result.sources] == ["D1", "D2"]
    assert result.sources[0].hit.slug == "faq"
    assert all(s.hit.slug != "old-policy" for s in result.sources)  # expired
    assert result.sources[0].score > result.sources[1].score
    assert result.best_similarity == pytest.approx(result.sources[0].hit.similarity)


async def test_retrieve_documents_empty_corpus() -> None:
    repo = FakeRepo()
    result = await retrieve_documents(
        "anything",
        FakeEmbedder().vector("anything"),
        repo=repo.retrieval,
        today=TODAY,
        candidates=20,
        top_k=6,
    )
    assert result.sources == []
    assert result.best_similarity is None
