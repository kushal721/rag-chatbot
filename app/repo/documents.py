"""documents and chunks: store a new document version and its chunks (FR-13).

Storing a version is one transaction: the previous active version becomes `superseded`, the
chunks of every older version are deleted, the new version and its chunks are inserted, and
active verified answers linked to any older version are flagged `needs_recheck` with reason
`document_updated` (docs/architecture.md section 2).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol

from pgvector import Vector
from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool

RECHECK_DOCUMENT_UPDATED = "document_updated"
RECHECK_DOCUMENT_RETIRED = "document_retired"


@dataclass(frozen=True)
class NewDocument:
    slug: str
    title: str
    filename: str | None
    mime: str | None
    effective_date: date
    valid_until: date | None
    content_hash: str | None


@dataclass(frozen=True)
class NewChunk:
    index: int
    text: str
    heading_path: str | None
    page_from: int | None
    page_to: int | None
    embedding: Sequence[float]


@dataclass(frozen=True)
class DocumentRecord:
    id: uuid.UUID
    slug: str
    title: str
    filename: str | None
    version: int
    status: str
    effective_date: date
    valid_until: date | None
    content_hash: str | None


@dataclass(frozen=True)
class DocumentSummary:
    """A row of the admin documents list: the newest version of one slug."""

    document: DocumentRecord
    uploaded_at: datetime
    chunks: int


@dataclass(frozen=True)
class StoredVersion:
    document: DocumentRecord
    superseded_id: uuid.UUID | None  # the version this one replaced, if any
    rechecked: int  # verified answers flagged for re-check


class DocumentsRepo(Protocol):
    async def get_active(self, slug: str) -> DocumentRecord | None:
        """The active version of `slug`, or None."""
        ...

    async def store_version(
        self, document: NewDocument, chunks: Sequence[NewChunk]
    ) -> StoredVersion:
        """Store `document` as the next version of its slug, replacing the old one."""
        ...

    async def count_chunks(self, document_id: uuid.UUID) -> int: ...

    async def get(self, document_id: uuid.UUID) -> DocumentRecord | None: ...

    async def list_documents(self) -> list[DocumentSummary]:
        """The newest version of every slug (active or retired), by title."""
        ...

    async def retire(self, document_id: uuid.UUID) -> tuple[DocumentRecord, int] | None:
        """Retire an active version in one transaction: status `retired`, its chunks deleted
        (search can't find it), linked active verified answers flagged `needs_recheck` with
        reason `document_retired`. The record and how many answers were flagged; None if the
        document isn't active."""
        ...


def _record(row: dict[str, Any]) -> DocumentRecord:
    return DocumentRecord(
        id=row["id"],
        slug=row["slug"],
        title=row["title"],
        filename=row["filename"],
        version=row["version"],
        status=row["status"],
        effective_date=row["effective_date"],
        valid_until=row["valid_until"],
        content_hash=row["content_hash"],
    )


class PgDocumentsRepo:
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> None:
        self._pool = pool

    async def get_active(self, slug: str) -> DocumentRecord | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, slug, title, filename, version, status, effective_date, valid_until,
                  content_hash
                from documents where slug = %s and status = 'active'
                """,
                (slug,),
            )
            row = await cur.fetchone()
        return None if row is None else _record(row)

    async def store_version(
        self, document: NewDocument, chunks: Sequence[NewChunk]
    ) -> StoredVersion:
        async with self._pool.connection() as conn, conn.transaction():
            # Serialise uploads of the same slug; released at commit.
            await conn.execute(
                "select pg_advisory_xact_lock(hashtext('documents:' || %s))", (document.slug,)
            )
            cur = await conn.execute(
                """
                update documents set status = 'superseded'
                where slug = %s and status = 'active'
                returning id
                """,
                (document.slug,),
            )
            old = await cur.fetchone()
            cur = await conn.execute(
                """
                insert into documents
                  (slug, title, filename, mime, version, effective_date, valid_until, content_hash)
                select %s, %s, %s, %s, coalesce(max(version), 0) + 1, %s, %s, %s
                from documents where slug = %s
                returning id, slug, title, filename, version, status, effective_date, valid_until,
                  content_hash
                """,
                (
                    document.slug,
                    document.title,
                    document.filename,
                    document.mime,
                    document.effective_date,
                    document.valid_until,
                    document.content_hash,
                    document.slug,
                ),
            )
            row = await cur.fetchone()
            if row is None:  # pragma: no cover - insert ... returning always returns a row
                raise RuntimeError("document insert returned no row")
            record = _record(row)
            await conn.execute(
                """
                delete from chunks where document_id in
                  (select id from documents where slug = %s and id <> %s)
                """,
                (document.slug, record.id),
            )
            async with conn.cursor() as chunk_cur:
                await chunk_cur.executemany(
                    """
                    insert into chunks
                      (document_id, chunk_index, page_from, page_to, heading_path, text, embedding)
                    values (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    [
                        (
                            record.id,
                            c.index,
                            c.page_from,
                            c.page_to,
                            c.heading_path,
                            c.text,
                            Vector(list(c.embedding)),
                        )
                        for c in chunks
                    ],
                )
            cur = await conn.execute(
                """
                update verified_answers
                set needs_recheck = true, recheck_reason = %s
                where status = 'active' and related_document_ids && array(
                  select id from documents where slug = %s and id <> %s)
                """,
                (RECHECK_DOCUMENT_UPDATED, document.slug, record.id),
            )
            rechecked = cur.rowcount
        return StoredVersion(
            document=record,
            superseded_id=None if old is None else old["id"],
            rechecked=max(rechecked, 0),
        )

    async def get(self, document_id: uuid.UUID) -> DocumentRecord | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, slug, title, filename, version, status, effective_date, valid_until,
                  content_hash
                from documents where id = %s
                """,
                (document_id,),
            )
            row = await cur.fetchone()
        return None if row is None else _record(row)

    async def list_documents(self) -> list[DocumentSummary]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select d.*, (select count(*) from chunks c where c.document_id = d.id) as chunks
                from (
                  select distinct on (slug) id, slug, title, filename, version, status,
                    effective_date, valid_until, content_hash, uploaded_at
                  from documents
                  order by slug, version desc
                ) d
                order by d.title, d.slug
                """
            )
            rows = await cur.fetchall()
        return [DocumentSummary(_record(r), r["uploaded_at"], int(r["chunks"])) for r in rows]

    async def retire(self, document_id: uuid.UUID) -> tuple[DocumentRecord, int] | None:
        async with self._pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """
                update documents set status = 'retired'
                where id = %s and status = 'active'
                returning id, slug, title, filename, version, status, effective_date,
                  valid_until, content_hash
                """,
                (document_id,),
            )
            row = await cur.fetchone()
            if row is None:
                return None
            await conn.execute("delete from chunks where document_id = %s", (document_id,))
            cur = await conn.execute(
                """
                update verified_answers set needs_recheck = true, recheck_reason = %s
                where status = 'active' and %s = any(related_document_ids)
                """,
                (RECHECK_DOCUMENT_RETIRED, document_id),
            )
            flagged = max(cur.rowcount, 0)
        return _record(row), flagged

    async def count_chunks(self, document_id: uuid.UUID) -> int:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "select count(*) as n from chunks where document_id = %s", (document_id,)
            )
            row = await cur.fetchone()
        return 0 if row is None else int(row["n"])
