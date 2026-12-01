"""Ingest one document: parse -> chunk -> embed -> store as a new version (FR-13).

Re-uploading a slug creates a new version; the repo supersedes the old one, deletes its chunks
and flags linked verified answers (docs/architecture.md section 2). An upload identical to the
active version (same bytes and metadata) is skipped, so re-running ingestion on a folder costs
no embedding calls and doesn't flag verified answers for re-check.
"""

import hashlib
import logging
from dataclasses import dataclass
from typing import Literal

from app.embeddings import Embedder
from app.ingest.chunk import chunk_document
from app.ingest.parse import DocumentKind, FrontMatter, ParseError, parse_document
from app.repo.documents import DocumentRecord, DocumentsRepo, NewChunk, NewDocument

logger = logging.getLogger(__name__)

MIME_TYPES: dict[DocumentKind, str] = {
    "pdf": "application/pdf",
    "markdown": "text/markdown",
    "text": "text/plain",
}

IngestOutcome = Literal["created", "updated", "unchanged"]


class IngestError(Exception):
    """The document can't be ingested; the message says why (shown to the admin)."""


@dataclass(frozen=True)
class IngestResult:
    filename: str
    slug: str
    version: int
    outcome: IngestOutcome
    chunks: int  # chunks stored (0 when unchanged)
    rechecked: int  # verified answers flagged for re-check


def _unchanged(active: DocumentRecord, meta: FrontMatter, content_hash: str) -> bool:
    return (
        active.content_hash == content_hash
        and active.title == meta.title
        and active.effective_date == meta.effective_date
        and active.valid_until == meta.valid_until
    )


async def ingest_document(
    filename: str,
    data: bytes,
    *,
    documents: DocumentsRepo,
    embedder: Embedder,
    max_bytes: int,
    meta: FrontMatter | None = None,
) -> IngestResult:
    """Ingest an uploaded file.

    `meta` (from the admin upload form) wins over Markdown front matter; one of the two must
    give slug, title and effective_date. Raises IngestError for unusable files; embedding and
    database errors propagate unchanged, and nothing is stored when anything fails.
    """
    try:
        parsed = parse_document(filename, data, max_bytes=max_bytes)
    except ParseError as exc:
        raise IngestError(str(exc)) from exc
    meta = meta or parsed.front_matter
    if meta is None:
        raise IngestError(
            f"{filename}: slug, title and effective_date are required "
            "(upload form or Markdown front matter)"
        )

    content_hash = hashlib.sha256(data).hexdigest()
    active = await documents.get_active(meta.slug)
    if active is not None and _unchanged(active, meta, content_hash):
        logger.info("document unchanged", extra={"slug": meta.slug, "version": active.version})
        return IngestResult(filename, meta.slug, active.version, "unchanged", 0, 0)

    chunks = chunk_document(parsed)
    if not chunks:  # pragma: no cover - parse_document rejects documents without text
        raise IngestError(f"{filename}: no text to index")
    vectors = await embedder.embed([c.embedding_text for c in chunks], "document")
    if len(vectors) != len(chunks):
        raise IngestError(
            f"{filename}: got {len(vectors)} embeddings for {len(chunks)} chunks; nothing stored"
        )

    stored = await documents.store_version(
        NewDocument(
            slug=meta.slug,
            title=meta.title,
            filename=filename,
            mime=MIME_TYPES[parsed.kind],
            effective_date=meta.effective_date,
            valid_until=meta.valid_until,
            content_hash=content_hash,
        ),
        [
            NewChunk(
                index=c.index,
                text=c.text,
                heading_path=c.heading_path or None,
                page_from=c.page_from,
                page_to=c.page_to,
                embedding=vector,
            )
            for c, vector in zip(chunks, vectors, strict=True)
        ],
    )
    outcome: IngestOutcome = "created" if stored.superseded_id is None else "updated"
    logger.info(
        "document ingested",
        extra={
            "slug": meta.slug,
            "version": stored.document.version,
            "outcome": outcome,
            "chunks": len(chunks),
            "rechecked": stored.rechecked,
        },
    )
    return IngestResult(
        filename, meta.slug, stored.document.version, outcome, len(chunks), stored.rechecked
    )
