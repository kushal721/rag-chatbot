"""scripts/similarity_report.py with fakes (no database, no network)."""

from datetime import date
from pathlib import Path

import pytest

from app.config import Settings
from app.ingest.index import ingest_document
from scripts.similarity_report import (
    load_data,
    percentile,
    run,
    table_row,
)
from tests.fakes import FakeEmbedder, FakeRepo

TODAY = date(2027, 1, 9)
SAMPLE_DOCS = Path(__file__).resolve().parents[2] / "data" / "sample-docs"


def settings(**kw: object) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[arg-type]


def test_percentile() -> None:
    assert percentile([3.0, 1.0, 2.0], 50) == 2.0
    assert percentile([0.0, 1.0], 5) == pytest.approx(0.05)
    assert percentile([0.7], 5) == 0.7
    assert percentile([1.0, 2.0, 3.0, 4.0], 100) == 4.0
    with pytest.raises(ValueError):
        percentile([], 50)


def test_table_row() -> None:
    row = table_row("Pairs", [0.5, 0.9, 0.7], "2027-01-09")
    assert row == "| Pairs | 0.500 | 0.520 | 0.700 | 0.900 | 2027-01-09, n=3 |"
    assert table_row("Pairs", [], "x") == "| Pairs | — | — | — | — | no data |"


def test_calibration_data_is_well_formed() -> None:
    data = load_data()
    assert len(data.answerable) >= 30
    assert len(data.out_of_scope) >= 10
    assert set(data.answerable).isdisjoint(data.out_of_scope)
    for kind in ("paraphrase", "unrelated", "same_template"):
        assert len(data.pairs[kind]) >= 15, kind
        assert all(a != b for a, b in data.pairs[kind])
    # Every eval question in an answerable category is included.
    assert "How high is Annapurna Base Camp?" in data.answerable


async def ingested_repo() -> FakeRepo:
    repo, embedder = FakeRepo(), FakeEmbedder()
    for path in sorted(SAMPLE_DOCS.glob("*.md")):
        if path.name != "README.md":
            await ingest_document(
                path.name,
                path.read_bytes(),
                documents=repo.documents,
                embedder=embedder,
                max_bytes=10**7,
            )
    return repo


async def test_report(capsys: pytest.CaptureFixture[str]) -> None:
    repo = await ingested_repo()
    code = await run([], settings(), retrieval=repo.retrieval, embedder=FakeEmbedder(), today=TODAY)
    out = capsys.readouterr().out
    assert code == 0
    assert "| Measurement (cosine) | min | p5 | median | max | Measured on |" in out
    for label in (
        "Best chunk, answerable questions",
        "Best chunk, out-of-scope questions",
        "Paraphrase pairs",
        "Unrelated pairs",
        "Same-template, different-entity pairs",
    ):
        assert f"| {label} | " in out
    assert "2027-01-09, gemini-embedding-001 (768d)" in out
    assert "Lowest answerable (best chunk):" in out


async def test_empty_corpus(capsys: pytest.CaptureFixture[str]) -> None:
    code = await run(
        [], settings(), retrieval=FakeRepo().retrieval, embedder=FakeEmbedder(), today=TODAY
    )
    assert code == 1
    assert "run scripts/ingest.py first" in capsys.readouterr().err


async def test_missing_settings(capsys: pytest.CaptureFixture[str]) -> None:
    assert await run(["--test"], settings(), today=TODAY) == 2
    assert "TEST_DATABASE_URL is not set" in capsys.readouterr().err
    assert await run([], settings(database_url="postgresql://x/y"), today=TODAY) == 2
    assert "GEMINI_API_KEY is not set" in capsys.readouterr().err
