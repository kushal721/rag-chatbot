"""Ingest every document in a folder: parse, chunk, embed (Gemini) and store (FR-13).

Usage:
    python scripts/ingest.py data/sample-docs          # DATABASE_URL
    python scripts/ingest.py data/sample-docs --test   # TEST_DATABASE_URL

Reads .pdf, .md, .markdown and .txt files (not subfolders); README files and hidden files are
skipped. Markdown files need front matter (slug, title, effective_date). A file whose slug
already exists becomes a new version; an unchanged file is skipped without embedding calls.
"""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run as a plain script

from app.config import Settings
from app.embeddings import Embedder, EmbeddingError, create_embedder
from app.ingest.index import IngestError, IngestResult, ingest_document
from app.ingest.parse import ParseError, document_kind
from app.repo.db import create_pool
from app.repo.documents import DocumentsRepo, PgDocumentsRepo


def document_files(folder: Path) -> list[Path]:
    """Supported files directly in `folder`, sorted by name."""
    files = []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.name.startswith(".") or path.stem.upper() == "README":
            continue
        try:
            document_kind(path.name)
        except ParseError:
            continue
        files.append(path)
    return files


def load_documents(folder: Path) -> list[tuple[str, bytes]]:
    """(filename, bytes) for each document file. Raises ValueError with a message to print."""
    if not folder.is_dir():
        raise ValueError(f"{folder} is not a folder.")
    files = document_files(folder)
    if not files:
        raise ValueError(f"No .pdf, .md or .txt documents in {folder}.")
    return [(path.name, path.read_bytes()) for path in files]


def _describe(result: IngestResult) -> str:
    line = f"{result.outcome:<9} {result.slug} v{result.version}"
    if result.outcome != "unchanged":
        line += f" ({result.chunks} chunks"
        if result.rechecked:
            line += f", {result.rechecked} verified answer(s) flagged for re-check"
        line += ")"
    return line


async def ingest_folder(
    files: Sequence[tuple[str, bytes]], documents: DocumentsRepo, embedder: Embedder, max_bytes: int
) -> int:
    """Ingest each file, printing one line per file. Returns the number of failures."""
    failures = 0
    for filename, data in files:
        try:
            result = await ingest_document(
                filename,
                data,
                documents=documents,
                embedder=embedder,
                max_bytes=max_bytes,
            )
        except (IngestError, EmbeddingError) as exc:
            failures += 1
            print(f"FAILED    {filename}: {exc}", file=sys.stderr)
            continue
        print(_describe(result))
    print(f"Done: {len(files) - failures} of {len(files)} file(s) ingested.")
    return failures


async def run(
    argv: list[str] | None = None,
    settings: Settings | None = None,
    *,
    documents: DocumentsRepo | None = None,
    embedder: Embedder | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path, help="folder with .pdf/.md/.txt documents")
    parser.add_argument("--test", action="store_true", help="use TEST_DATABASE_URL")
    args = parser.parse_args(argv)
    settings = settings or Settings()
    max_bytes = settings.max_upload_mb * 1_048_576

    try:
        files = load_documents(args.folder)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    if documents is not None and embedder is not None:  # tests
        return 1 if await ingest_folder(files, documents, embedder, max_bytes) else 0

    name = "TEST_DATABASE_URL" if args.test else "DATABASE_URL"
    url = settings.test_database_url if args.test else settings.database_url
    if url is None:
        print(f"{name} is not set.", file=sys.stderr)
        return 2
    if settings.gemini_api_key is None:
        print("GEMINI_API_KEY is not set (add it to .env).", file=sys.stderr)
        return 2
    pool = create_pool(url.get_secret_value(), max_size=1)
    await pool.open()
    try:
        async with httpx.AsyncClient(timeout=60.0) as http:
            failures = await ingest_folder(
                files, PgDocumentsRepo(pool), create_embedder(settings, http), max_bytes
            )
    finally:
        await pool.close()
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
