"""Hybrid document retrieval: vector + full-text candidates, reciprocal rank fusion, source IDs.

docs/answer-pipeline.md section 3, step 3. `fuse` is pure; `retrieve_documents` only adds the
two repo searches around it.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from app.repo.retrieval import ChunkHit, RetrievalRepo

RRF_K = 60


@dataclass(frozen=True)
class DocumentSource:
    id: str  # "D1", "D2", ... in fused order, used for citation
    hit: ChunkHit
    score: float  # reciprocal rank fusion score


@dataclass(frozen=True)
class DocumentRetrieval:
    sources: list[DocumentSource]
    # Highest cosine similarity among all candidates (None when there are none); compared
    # with RETRIEVAL_MIN_SIMILARITY to skip the LLM when nothing is relevant.
    best_similarity: float | None


def fuse(
    rankings: Sequence[Sequence[ChunkHit]], *, top_k: int, k: int = RRF_K
) -> list[tuple[ChunkHit, float]]:
    """Reciprocal rank fusion: score = sum of 1 / (k + rank) over the rankings (rank from 1).

    Ties go to the chunk with the higher cosine similarity, then the lower chunk id, so the
    order is deterministic.
    """
    if top_k <= 0:
        raise ValueError("top_k must be positive")
    scores: dict[int, float] = {}
    hits: dict[int, ChunkHit] = {}
    for ranking in rankings:
        seen: set[int] = set()
        for rank, hit in enumerate(ranking, start=1):
            if hit.chunk_id in seen:  # a ranking lists each chunk once; ignore repeats
                continue
            seen.add(hit.chunk_id)
            hits.setdefault(hit.chunk_id, hit)
            scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + 1.0 / (k + rank)
    order = sorted(scores, key=lambda cid: (-scores[cid], -hits[cid].similarity, cid))
    return [(hits[cid], scores[cid]) for cid in order[:top_k]]


async def retrieve_documents(
    question: str,
    embedding: Sequence[float],
    *,
    repo: RetrievalRepo,
    today: date,
    candidates: int,
    top_k: int,
) -> DocumentRetrieval:
    """`today` is the business-timezone date; documents past `valid_until` are excluded."""
    vector_hits = await repo.vector_search(embedding, today=today, limit=candidates)
    text_hits = await repo.text_search(question, embedding, today=today, limit=candidates)
    fused = fuse([vector_hits, text_hits], top_k=top_k)
    best = max((h.similarity for h in (*vector_hits, *text_hits)), default=None)
    return DocumentRetrieval(
        sources=[
            DocumentSource(id=f"D{i}", hit=hit, score=score)
            for i, (hit, score) in enumerate(fused, start=1)
        ],
        best_similarity=best,
    )
