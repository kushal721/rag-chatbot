"""Chunk search for retrieval: vector (pgvector cosine) and full-text (tsvector) candidates.

Only chunks of `active` documents that are not past `valid_until` are searched
(docs/answer-pipeline.md section 3, step 3). Both searches return the cosine similarity of
each hit to the question, so the pipeline knows how relevant a full-text-only hit is too.

Full-text search parses the question with `websearch_to_tsquery` (stemming, stop words,
quoted phrases) and then ORs the terms: a natural-language question rarely contains every
word of the passage that answers it, so the AND query it produces would miss most matches.
`ts_rank_cd` still ranks chunks that match more terms higher.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from pgvector import Vector
from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool


@dataclass(frozen=True)
class ChunkHit:
    chunk_id: int
    document_id: uuid.UUID
    slug: str
    title: str
    chunk_index: int
    heading_path: str | None
    text: str
    page_from: int | None
    page_to: int | None
    similarity: float  # cosine similarity to the question embedding


class RetrievalRepo(Protocol):
    async def vector_search(
        self, embedding: Sequence[float], *, today: date, limit: int
    ) -> list[ChunkHit]:
        """Nearest chunks by cosine similarity, most similar first."""
        ...

    async def text_search(
        self, query: str, embedding: Sequence[float], *, today: date, limit: int
    ) -> list[ChunkHit]:
        """Chunks matching any query term, best full-text rank first."""
        ...


def _hit(row: dict[str, Any]) -> ChunkHit:
    return ChunkHit(
        chunk_id=row["chunk_id"],
        document_id=row["document_id"],
        slug=row["slug"],
        title=row["title"],
        chunk_index=row["chunk_index"],
        heading_path=row["heading_path"],
        text=row["text"],
        page_from=row["page_from"],
        page_to=row["page_to"],
        similarity=float(row["similarity"]),
    )


class PgRetrievalRepo:
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> None:
        self._pool = pool

    async def vector_search(
        self, embedding: Sequence[float], *, today: date, limit: int
    ) -> list[ChunkHit]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select c.id as chunk_id, c.document_id, d.slug, d.title, c.chunk_index,
                  c.heading_path, c.text, c.page_from, c.page_to,
                  1 - (c.embedding <=> %(q)s) as similarity
                from chunks c join documents d on d.id = c.document_id
                where d.status = 'active' and (d.valid_until is null or d.valid_until >= %(today)s)
                order by c.embedding <=> %(q)s, c.id
                limit %(limit)s
                """,
                {"q": Vector(list(embedding)), "today": today, "limit": limit},
            )
            rows = await cur.fetchall()
        return [_hit(row) for row in rows]

    async def text_search(
        self, query: str, embedding: Sequence[float], *, today: date, limit: int
    ) -> list[ChunkHit]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                with q as (
                  select replace(websearch_to_tsquery('english', %(query)s)::text, ' & ', ' | ')
                    ::tsquery as tsq
                )
                select c.id as chunk_id, c.document_id, d.slug, d.title, c.chunk_index,
                  c.heading_path, c.text, c.page_from, c.page_to,
                  1 - (c.embedding <=> %(q)s) as similarity
                from q, chunks c join documents d on d.id = c.document_id
                where c.tsv @@ q.tsq
                  and d.status = 'active' and (d.valid_until is null or d.valid_until >= %(today)s)
                order by ts_rank_cd(c.tsv, q.tsq) desc, c.id
                limit %(limit)s
                """,
                {"query": query, "q": Vector(list(embedding)), "today": today, "limit": limit},
            )
            rows = await cur.fetchall()
        return [_hit(row) for row in rows]
