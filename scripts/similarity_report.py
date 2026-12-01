"""Similarity report for threshold calibration (docs/answer-pipeline.md section 2.1).

Usage:
    python scripts/similarity_report.py          # DATABASE_URL
    python scripts/similarity_report.py --test   # TEST_DATABASE_URL

Needs ingested documents (scripts/ingest.py) and GEMINI_API_KEY: it calls real embeddings, so
run it manually, never in CI. Questions come from data/seed/eval_cases.yaml plus
data/seed/similarity_pairs.yaml. Prints the section 2.1 table in Markdown and the questions
nearest the boundaries.
"""

import argparse
import asyncio
import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run as a plain script

from app.clock import SystemClock
from app.config import Settings
from app.embeddings import Embedder, EmbeddingError, create_embedder
from app.repo.db import create_pool
from app.repo.retrieval import PgRetrievalRepo, RetrievalRepo

ROOT = Path(__file__).resolve().parents[1]
EVAL_CASES = ROOT / "data" / "seed" / "eval_cases.yaml"
PAIRS = ROOT / "data" / "seed" / "similarity_pairs.yaml"
ANSWERABLE_CATEGORIES = frozenset({"docs_fact", "live_data", "multi_fact", "phrasing"})
PAIR_KINDS = (
    ("paraphrase", "Paraphrase pairs"),
    ("unrelated", "Unrelated pairs"),
    ("same_template", "Same-template, different-entity pairs"),
)


@dataclass(frozen=True)
class CalibrationData:
    answerable: list[str]
    out_of_scope: list[str]
    pairs: dict[str, list[tuple[str, str]]]


def load_data(eval_path: Path = EVAL_CASES, pairs_path: Path = PAIRS) -> CalibrationData:
    cases: list[dict[str, Any]] = yaml.safe_load(eval_path.read_text()) or []
    extra: dict[str, Any] = yaml.safe_load(pairs_path.read_text()) or {}
    answerable = [c["question"] for c in cases if c.get("category") in ANSWERABLE_CATEGORIES]
    out_of_scope = [c["question"] for c in cases if c.get("category") == "out_of_scope"]
    pairs = {}
    for kind, _ in PAIR_KINDS:
        pairs[kind] = [(str(a), str(b)) for a, b in extra.get(kind, [])]
    return CalibrationData(
        answerable=_unique(answerable + list(extra.get("answerable", []))),
        out_of_scope=_unique(out_of_scope + list(extra.get("out_of_scope", []))),
        pairs=pairs,
    )


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def percentile(values: Sequence[float], p: float) -> float:
    """Linear-interpolation percentile (p in 0..100) of a non-empty sequence."""
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    position = (len(ordered) - 1) * p / 100
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def table_row(label: str, values: Sequence[float], measured_on: str) -> str:
    if not values:
        return f"| {label} | — | — | — | — | no data |"
    stats = (min(values), percentile(values, 5), percentile(values, 50), max(values))
    cells = " | ".join(f"{v:.3f}" for v in stats)
    return f"| {label} | {cells} | {measured_on}, n={len(values)} |"


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


async def best_chunk_similarities(
    questions: Sequence[str], embedder: Embedder, retrieval: RetrievalRepo, today: date
) -> list[tuple[float, str, str]]:
    """(similarity, question, best chunk's document slug) per question."""
    if not questions:
        return []
    vectors = await embedder.embed(questions, "query")
    results = []
    for question, vector in zip(questions, vectors, strict=True):
        hits = await retrieval.vector_search(vector, today=today, limit=1)
        if not hits:
            raise LookupError("no chunks to search; run scripts/ingest.py first")
        results.append((hits[0].similarity, question, hits[0].slug))
    return results


async def pair_similarities(
    pairs: Sequence[tuple[str, str]], embedder: Embedder
) -> list[tuple[float, str, str]]:
    if not pairs:
        return []
    texts = [t for pair in pairs for t in pair]
    vectors = await embedder.embed(texts, "query")
    return [(cosine(vectors[2 * i], vectors[2 * i + 1]), a, b) for i, (a, b) in enumerate(pairs)]


async def report(
    data: CalibrationData,
    embedder: Embedder,
    retrieval: RetrievalRepo,
    today: date,
    measured_on: str,
) -> str:
    answerable = await best_chunk_similarities(data.answerable, embedder, retrieval, today)
    out_of_scope = await best_chunk_similarities(data.out_of_scope, embedder, retrieval, today)
    pairs = {kind: await pair_similarities(data.pairs[kind], embedder) for kind, _ in PAIR_KINDS}

    lines = [
        "| Measurement (cosine) | min | p5 | median | max | Measured on |",
        "|---|---|---|---|---|---|",
        table_row("Best chunk, answerable questions", [s for s, *_ in answerable], measured_on),
        table_row("Best chunk, out-of-scope questions", [s for s, *_ in out_of_scope], measured_on),
    ]
    for kind, label in PAIR_KINDS:
        lines.append(table_row(label, [s for s, *_ in pairs[kind]], measured_on))

    def section(title: str, rows: list[tuple[float, str, str]], reverse: bool, joiner: str) -> None:
        lines.extend(["", f"{title}:"])
        for score, a, b in sorted(rows, reverse=reverse)[:5]:
            lines.append(f"  {score:.3f}  {a}{joiner}{b}")

    section("Lowest answerable (best chunk)", answerable, False, "  -> ")
    section("Highest out-of-scope (best chunk)", out_of_scope, True, "  -> ")
    section("Lowest paraphrase pairs", pairs["paraphrase"], False, "  |  ")
    section("Highest unrelated pairs", pairs["unrelated"], True, "  |  ")
    return "\n".join(lines)


async def run(
    argv: list[str] | None = None,
    settings: Settings | None = None,
    *,
    retrieval: RetrievalRepo | None = None,
    embedder: Embedder | None = None,
    today: date | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--test", action="store_true", help="use TEST_DATABASE_URL")
    args = parser.parse_args(argv)
    settings = settings or Settings()
    today = today or SystemClock().now().astimezone(ZoneInfo(settings.business_timezone)).date()
    measured_on = f"{today}, {settings.embedding_model} ({settings.embedding_dim}d)"
    data = load_data()

    async def produce(retrieval: RetrievalRepo, embedder: Embedder) -> int:
        try:
            print(await report(data, embedder, retrieval, today, measured_on))
        except (EmbeddingError, LookupError) as exc:
            print(f"Report failed: {exc}", file=sys.stderr)
            return 1
        return 0

    if retrieval is not None and embedder is not None:  # tests
        return await produce(retrieval, embedder)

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
            return await produce(PgRetrievalRepo(pool), create_embedder(settings, http))
    finally:
        await pool.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
