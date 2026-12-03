"""`--prepare` for the evaluation runner (docs/accuracy-reports.md "Test database").

Checks every input first, then migrates, empties the test database except schema_migrations
and the evaluation tables, ingests the sample documents, seeds live data and the verified
answers (embedding each question), and upserts the cases. The same code as the `scripts/`
commands. Only ever called with the test database (eval_runner.evaluation_database_url).
"""

import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

from app.business import BusinessConfig
from app.config import Settings
from app.embeddings import Embedder
from app.ingest.folder import load_documents
from app.ingest.index import ingest_document
from app.livedata.seed import apply_seed, load_seed
from app.repo import Repos
from app.repo.verified import NewVerifiedAnswer
from app.reports.eval_cases import EvalFileError, load_eval_seed

logger = logging.getLogger(__name__)

APPROVED_BY = "seed"


class PrepareError(Exception):
    """An input that can't be used. Raised before any write, except for a verified answer that
    names a document the sample documents don't have (CI checks that: test_eval_seed.py)."""


async def prepare(
    *,
    repos: Repos,
    embedder: Embedder,
    settings: Settings,
    business: BusinessConfig,
    seed_folder: Path,
    docs_folder: Path,
    migrate: Callable[[], Awaitable[list[str]]],
    reset: Callable[[], Awaitable[None]],
    progress: Callable[[str], None],
) -> None:
    try:
        sets = load_seed(seed_folder)
        cases, answers = load_eval_seed(seed_folder, sets, business.entities)
        files = load_documents(docs_folder)
    except (ValueError, EvalFileError) as exc:
        raise PrepareError(str(exc)) from None
    slugs = {s for a in answers for s in a.related_documents}

    applied = await migrate()
    progress(f"migrations: {len(applied)} applied")
    await reset()
    progress("test database emptied (evaluation history kept)")

    max_bytes = settings.max_upload_mb * 1_048_576
    for filename, data in files:
        result = await ingest_document(
            filename, data, documents=repos.documents, embedder=embedder, max_bytes=max_bytes
        )
        progress(f"document {result.slug} v{result.version}: {result.chunks} chunks")

    for line in await apply_seed(sets, repos.live_data):
        progress(f"live data {line.strip()}")

    documents = {s.document.slug: s.document.id for s in await repos.documents.list_documents()}
    unknown = sorted(slugs - set(documents))
    if unknown:
        raise PrepareError(f"verified answers name unknown documents: {', '.join(unknown)}")
    vectors = await embedder.embed([a.question for a in answers], "query") if answers else []
    for answer, vector in zip(answers, vectors, strict=True):
        await repos.verified.create(
            NewVerifiedAnswer(
                question=answer.question,
                answer_template=answer.answer_template,
                embedding=vector,
                related_document_ids=tuple(documents[s] for s in answer.related_documents),
                review_by=answer.review_by,
                approved_by=APPROVED_BY,
            )
        )
    progress(f"verified answers: {len(answers)}")

    counts = await repos.eval_cases.seed_manual(cases)
    progress(
        f"eval cases: {counts.added} added, {counts.changed} changed, "
        f"{counts.unchanged} unchanged, {counts.retired} retired"
    )
