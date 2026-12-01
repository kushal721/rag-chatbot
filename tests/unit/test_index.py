"""ingest_document: parse -> chunk -> embed -> store, with fakes."""

from datetime import date

import pytest

from app.embeddings import EmbeddingError
from app.ingest.index import IngestError, ingest_document
from app.ingest.parse import FrontMatter
from tests.fakes import FakeDocumentsRepo, FakeEmbedder, FakeVerifiedAnswer
from tests.pdfs import make_pdf

MAX = 1_048_576


def markdown(body: str = "## Itinerary\n\nDay 1: drive to Nayapul.\n", **meta: str) -> bytes:
    front = {
        "slug": "poon-hill-trek",
        "title": "Ghorepani Poon Hill Trek",
        "effective_date": "2026-12-01",
        "valid_until": "",
    } | meta
    lines = "".join(f"{k}: {v}\n" for k, v in front.items())
    return f"---\n{lines}---\n# Ghorepani Poon Hill Trek\n\n{body}".encode()


@pytest.fixture
def repo() -> FakeDocumentsRepo:
    return FakeDocumentsRepo()


@pytest.fixture
def embedder() -> FakeEmbedder:
    return FakeEmbedder()


async def test_markdown_created(repo: FakeDocumentsRepo, embedder: FakeEmbedder) -> None:
    result = await ingest_document(
        "poon-hill-trek.md", markdown(), documents=repo, embedder=embedder, max_bytes=MAX
    )
    assert (result.slug, result.version, result.outcome) == ("poon-hill-trek", 1, "created")
    assert result.chunks >= 1
    assert result.rechecked == 0

    doc = await repo.get_active("poon-hill-trek")
    assert doc is not None
    assert doc.title == "Ghorepani Poon Hill Trek"
    assert doc.filename == "poon-hill-trek.md"
    assert doc.effective_date == date(2026, 12, 1)
    assert doc.content_hash is not None and len(doc.content_hash) == 64

    stored = repo.chunks[doc.id]
    assert len(stored) == result.chunks
    assert [c.index for c in stored] == list(range(len(stored)))
    # Embedded as documents, with the heading path for context.
    texts, task = embedder.calls[0]
    assert task == "document"
    assert texts[-1].startswith("Ghorepani Poon Hill Trek")
    assert "Itinerary" in texts[-1]
    assert list(stored[-1].embedding) == embedder.vector(texts[-1])
    assert stored[-1].heading_path is not None


async def test_unchanged_upload_skipped(repo: FakeDocumentsRepo, embedder: FakeEmbedder) -> None:
    await ingest_document(
        "poon-hill-trek.md", markdown(), documents=repo, embedder=embedder, max_bytes=MAX
    )
    again = await ingest_document(
        "poon-hill-trek.md", markdown(), documents=repo, embedder=embedder, max_bytes=MAX
    )
    assert (again.outcome, again.version, again.chunks) == ("unchanged", 1, 0)
    assert len(embedder.calls) == 1  # no second embedding call
    assert len(repo.documents) == 1


async def test_changed_upload_creates_version_and_flags_answers(
    repo: FakeDocumentsRepo, embedder: FakeEmbedder
) -> None:
    first = await ingest_document(
        "poon-hill-trek.md", markdown(), documents=repo, embedder=embedder, max_bytes=MAX
    )
    old = await repo.get_active("poon-hill-trek")
    assert old is not None
    repo.verified_answers.append(FakeVerifiedAnswer([old.id]))

    second = await ingest_document(
        "poon-hill-trek.md",
        markdown("## Itinerary\n\nDay 1: drive to Hile.\n"),
        documents=repo,
        embedder=embedder,
        max_bytes=MAX,
    )
    assert (second.outcome, second.version, second.rechecked) == ("updated", 2, 1)
    assert first.version == 1
    assert repo.documents[old.id].status == "superseded"
    assert repo.verified_answers[0].needs_recheck is True


async def test_changed_metadata_only_creates_version(
    repo: FakeDocumentsRepo, embedder: FakeEmbedder
) -> None:
    data = b"Plain text about permits."
    meta = FrontMatter(slug="permits", title="Permits", effective_date=date(2026, 12, 1))
    await ingest_document(
        "permits.txt", data, documents=repo, embedder=embedder, max_bytes=MAX, meta=meta
    )
    expired = meta.model_copy(update={"valid_until": date(2026, 12, 31)})
    result = await ingest_document(
        "permits.txt", data, documents=repo, embedder=embedder, max_bytes=MAX, meta=expired
    )
    assert (result.outcome, result.version) == ("updated", 2)


async def test_meta_overrides_front_matter(repo: FakeDocumentsRepo, embedder: FakeEmbedder) -> None:
    meta = FrontMatter(slug="poon-hill", title="Poon Hill", effective_date=date(2027, 1, 1))
    result = await ingest_document(
        "poon-hill-trek.md", markdown(), documents=repo, embedder=embedder, max_bytes=MAX, meta=meta
    )
    assert result.slug == "poon-hill"
    doc = await repo.get_active("poon-hill")
    assert doc is not None and doc.title == "Poon Hill"


async def test_pdf_with_meta_keeps_pages(repo: FakeDocumentsRepo, embedder: FakeEmbedder) -> None:
    pdf = make_pdf(["Altitude sickness basics.", "Evacuation and insurance."])
    meta = FrontMatter(slug="altitude", title="Altitude", effective_date=date(2026, 12, 1))
    result = await ingest_document(
        "altitude.pdf", pdf, documents=repo, embedder=embedder, max_bytes=MAX, meta=meta
    )
    doc = await repo.get_active("altitude")
    assert doc is not None
    pages = [(c.page_from, c.page_to) for c in repo.chunks[doc.id]]
    assert pages[0][0] == 1
    assert pages[-1][1] == 2
    assert result.chunks == len(pages)


async def test_missing_metadata(repo: FakeDocumentsRepo, embedder: FakeEmbedder) -> None:
    with pytest.raises(IngestError, match="slug, title and effective_date"):
        await ingest_document(
            "notes.txt", b"Some notes.", documents=repo, embedder=embedder, max_bytes=MAX
        )
    assert repo.documents == {}


async def test_parse_error_becomes_ingest_error(
    repo: FakeDocumentsRepo, embedder: FakeEmbedder
) -> None:
    with pytest.raises(IngestError, match="unsupported file type"):
        await ingest_document("x.docx", b"data", documents=repo, embedder=embedder, max_bytes=MAX)


async def test_embedding_failure_stores_nothing(repo: FakeDocumentsRepo) -> None:
    class FailingEmbedder(FakeEmbedder):
        async def embed(self, texts: object, task: object) -> list[list[float]]:
            raise EmbeddingError("quota exceeded")

    with pytest.raises(EmbeddingError):
        await ingest_document(
            "poon-hill-trek.md",
            markdown(),
            documents=repo,
            embedder=FailingEmbedder(),
            max_bytes=MAX,
        )
    assert repo.documents == {}


async def test_wrong_embedding_count_rejected(repo: FakeDocumentsRepo) -> None:
    class ShortEmbedder(FakeEmbedder):
        async def embed(self, texts: object, task: object) -> list[list[float]]:
            return []

    with pytest.raises(IngestError, match="embeddings"):
        await ingest_document(
            "poon-hill-trek.md", markdown(), documents=repo, embedder=ShortEmbedder(), max_bytes=MAX
        )
    assert repo.documents == {}
