"""scripts/ingest.py with fakes (no database, no network)."""

from pathlib import Path

import pytest

from app.config import Settings
from scripts.ingest import document_files, run
from tests.fakes import FakeDocumentsRepo, FakeEmbedder

SAMPLE_DOCS = Path(__file__).resolve().parents[2] / "data" / "sample-docs"


def settings(**kw: object) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[arg-type]


def write_doc(folder: Path, slug: str, body: str = "Some text.") -> None:
    (folder / f"{slug}.md").write_text(
        f"---\nslug: {slug}\ntitle: {slug.title()}\neffective_date: 2026-12-01\n---\n"
        f"# {slug.title()}\n\n{body}\n"
    )


def test_document_files_skips_readme_hidden_and_other_types(tmp_path: Path) -> None:
    for name in ["b.md", "a.txt", "c.pdf", "README.md", ".hidden.md", "notes.docx"]:
        (tmp_path / name).write_text("x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "d.md").write_text("x")
    assert [p.name for p in document_files(tmp_path)] == ["a.txt", "b.md", "c.pdf"]


async def test_ingests_sample_docs(capsys: pytest.CaptureFixture[str]) -> None:
    repo = FakeDocumentsRepo()
    code = await run([str(SAMPLE_DOCS)], settings(), documents=repo, embedder=FakeEmbedder())
    out = capsys.readouterr().out
    expected = len(document_files(SAMPLE_DOCS))
    assert code == 0
    assert f"Done: {expected} of {expected} file(s) ingested." in out
    assert len(repo.documents) == expected
    assert await repo.get_active("booking-policy-2025-old") is not None

    # Second run: nothing changed, nothing re-embedded.
    embedder = FakeEmbedder()
    assert await run([str(SAMPLE_DOCS)], settings(), documents=repo, embedder=embedder) == 0
    assert embedder.calls == []
    assert capsys.readouterr().out.count("unchanged") == expected


async def test_reports_new_version(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = FakeDocumentsRepo()
    write_doc(tmp_path, "permits")
    await run([str(tmp_path)], settings(), documents=repo, embedder=FakeEmbedder())
    write_doc(tmp_path, "permits", "Changed text.")
    await run([str(tmp_path)], settings(), documents=repo, embedder=FakeEmbedder())
    assert "updated   permits v2 (1 chunks)" in capsys.readouterr().out


async def test_bad_file_reported_others_ingested(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_doc(tmp_path, "permits")
    (tmp_path / "no-front-matter.md").write_text("# Hello\n\nNo metadata here.\n")
    repo = FakeDocumentsRepo()
    code = await run([str(tmp_path)], settings(), documents=repo, embedder=FakeEmbedder())
    captured = capsys.readouterr()
    assert code == 1
    assert "FAILED    no-front-matter.md" in captured.err
    assert "Done: 1 of 2 file(s) ingested." in captured.out
    assert await repo.get_active("permits") is not None


async def test_not_a_folder(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert await run([str(tmp_path / "missing")], settings()) == 2
    assert "is not a folder" in capsys.readouterr().err


async def test_empty_folder(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert await run([str(tmp_path)], settings()) == 2
    assert "No .pdf, .md or .txt documents" in capsys.readouterr().err


async def test_missing_database_url(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_doc(tmp_path, "permits")
    assert await run([str(tmp_path), "--test"], settings()) == 2
    assert "TEST_DATABASE_URL is not set" in capsys.readouterr().err


async def test_missing_gemini_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_doc(tmp_path, "permits")
    assert await run([str(tmp_path)], settings(database_url="postgresql://x/y")) == 2
    assert "GEMINI_API_KEY is not set" in capsys.readouterr().err
