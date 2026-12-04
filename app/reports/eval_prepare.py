"""`--prepare` for the evaluation runner (docs/accuracy-reports.md "Test database").

Checks every input first, then migrates, empties the test database except schema_migrations
and the evaluation tables, ingests the sample documents, seeds live data and the verified
answers (embedding each question), and upserts the cases. The same code as the `scripts/`
commands. Only ever called with the test database (eval_runner.evaluation_database_url).

Cases created by approval in production (`approved`, read by the runner) are copied in with
their verified answers and the same case ids, so their results can be published (#77). One
that can't run on the seed data is skipped and reported.
"""

import logging
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

from app.business import BusinessConfig
from app.config import Settings
from app.embeddings import Embedder
from app.ingest.folder import load_documents
from app.ingest.index import ingest_document
from app.livedata.seed import apply_seed, load_seed
from app.repo import Repos
from app.repo.eval_cases import ApprovedCase
from app.repo.verified import NewVerifiedAnswer
from app.reports.eval_cases import (
    EvalFileError,
    approved_problems,
    load_eval_seed,
    seed_snapshot,
)

logger = logging.getLogger(__name__)

APPROVED_BY = "seed"
APPROVED_IN_PRODUCTION = "production"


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
    approved: Sequence[ApprovedCase] | None = None,
) -> None:
    """`approved` None: production wasn't read (no DATABASE_URL); the copies already in the
    test database stay as they are, inactive cases included."""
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

    if approved is None:
        progress("cases from approval: not copied (DATABASE_URL not set)")
        return
    snapshot = seed_snapshot(sets)
    definitions = {s.definition.name: s.definition for s in sets}
    usable: list[ApprovedCase] = []
    for case in approved:
        problems = approved_problems(case, snapshot, business.entities, definitions)
        if problems:
            progress(f"skipped a case from approval: {'; '.join(problems)}")
        else:
            usable.append(case)
    vectors = await embedder.embed([c.answer_question for c in usable], "query") if usable else []
    items = []
    for case, vector in zip(usable, vectors, strict=True):
        created = await repos.verified.create(
            NewVerifiedAnswer(
                question=case.answer_question,
                answer_template=case.answer_template,
                embedding=vector,
                related_document_ids=tuple(
                    documents[d] for d in case.related_documents if d in documents
                ),
                review_by=case.review_by,
                approved_by=APPROVED_IN_PRODUCTION,
            )
        )
        items.append((case, created.id))
    imported, deactivated = await repos.eval_cases.import_approved(items)
    progress(
        f"cases from approval: {imported} copied, {len(approved) - imported} skipped, "
        f"{deactivated} no longer approved"
    )
