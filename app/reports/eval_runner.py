"""Offline accuracy evaluation (docs/accuracy-reports.md section 1, FR-18).

Usage:
    python -m app.reports.eval_runner --prepare --cases data/seed/eval_cases.yaml --report reports/
    python -m app.reports.eval_runner --filter docs_fact --pause 4

Runs every active case in `eval_cases` through the real answer pipeline (real LLM and
embeddings, fixed clock), grades it (`grading.py`), stores `eval_runs` / `eval_results` and
writes `reports/eval-YYYY-MM-DD.md`.

It runs only against TEST_DATABASE_URL and refuses to start without it, or when it equals
DATABASE_URL. DATABASE_URL, when set, is used twice and never emptied: `--prepare` reads the
cases from approval from it, and `--publish` inserts the finished run. Questions are not
logged: the run is recorded in `eval_results` only.
"""

import argparse
import asyncio
import dataclasses
import logging
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from app.business import BusinessConfigError, load_business_config
from app.clock import Clock, FrozenClock, SystemClock
from app.config import Settings
from app.embeddings import EmbeddingError, create_embedder
from app.ingest.index import IngestError
from app.livedata.service import load_snapshot
from app.llm import create_llm
from app.pipeline.answer import PipelineDeps, PipelineResult, answer_question
from app.pipeline.generate import load_prompt
from app.repo import postgres_repos
from app.repo.db import connect, create_pool
from app.repo.eval_cases import ApprovedCase, PgEvalCasesRepo
from app.repo.eval_runs import (
    EvalRun,
    EvalRunsRepo,
    NewResult,
    NewRun,
    PgEvalRunsRepo,
    PublishedResult,
    StoredCase,
)
from app.repo.eval_runs import reset_for_evaluation as reset_tables
from app.repo.live_data import LiveDataRepo
from app.repo.migrations import MigrationError, apply, discover
from app.reports.eval_prepare import PrepareError, prepare
from app.reports.grading import (
    CaseResult,
    LiveValue,
    LiveValues,
    ReportInfo,
    blocked_draft,
    grade,
    grade_draft,
    metrics,
    pct,
    render_markdown,
)

logger = logging.getLogger(__name__)

# The pipeline's clock for every case (docs/testing.md): departures in the seed data are then
# all in the future, and "the next departure" has one answer.
EVAL_NOW = datetime(2027, 1, 9, 10, 0, tzinfo=ZoneInfo("Asia/Kathmandu"))
DEFAULT_PAUSE_S = 2.0  # between cases, for free-tier rate limits
# Recorded with each run (never secrets).
RUN_SETTINGS = (
    "llm_provider",
    "llm_model",
    "llm_temperature",
    "llm_max_tool_rounds",
    "llm_fallback_provider",
    "llm_fallback_model",
    "embedding_model",
    "embedding_dim",
    "verified_direct_threshold",
    "verified_context_threshold",
    "retrieval_min_similarity",
    "retrieval_top_k",
    "retrieval_candidates",
    "related_min_similarity",
)


def say(text: object, *, error: bool = False) -> None:
    """Command-line output (this module is also a CLI; app logic logs instead)."""
    (sys.stderr if error else sys.stdout).write(f"{text}\n")


class RefusedError(Exception):
    """The evaluation must not run; the message says why."""


def evaluation_database_url(settings: Settings) -> str:
    """TEST_DATABASE_URL, the only database the evaluation runs against and empties. It must
    differ from DATABASE_URL, so a production database can never be evaluated or emptied."""
    if settings.test_database_url is None:
        raise RefusedError(
            "TEST_DATABASE_URL is not set. The evaluation only runs against a separate test "
            "database."
        )
    url = settings.test_database_url.get_secret_value()
    if settings.database_url is not None and settings.database_url.get_secret_value() == url:
        raise RefusedError(
            "TEST_DATABASE_URL is the same as DATABASE_URL. The evaluation empties its "
            "database; point TEST_DATABASE_URL at a separate one."
        )
    return url


def model_name(settings: Settings) -> str:
    if not settings.llm_model:
        return settings.llm_provider
    return f"{settings.llm_provider}:{settings.llm_model}"


def select_cases(cases: Sequence[StoredCase], text: str | None) -> list[StoredCase]:
    """Cases whose id or category contains `text` (case-insensitive); all without one."""
    if not text:
        return list(cases)
    needle = text.lower()
    return [c for c in cases if needle in c.case.slug.lower() or needle in c.case.category]


async def live_values(cases: Sequence[StoredCase], repo: LiveDataRepo) -> LiveValues:
    """The current value of every live check, read once at the start of the run."""
    checks = {(k["dataset"], k["key"], k["field"]) for c in cases for k in c.case.live_checks}
    snapshot = await load_snapshot(repo, {dataset for dataset, _, _ in checks})
    definitions = {d.name: d.definition for d in await repo.list_datasets()}
    values: dict[tuple[str, str, str], LiveValue] = {}
    for dataset, key, field in checks:
        row = snapshot.get(dataset, {}).get(key)
        definition = definitions.get(dataset)
        field_def = definition.field(field) if definition else None
        values[(dataset, key, field)] = LiveValue(
            None if row is None else row.values.get(field),
            field_def.type if field_def else None,
        )
    return values


def case_result(stored: StoredCase, result: PipelineResult, live: LiveValues) -> CaseResult:
    graded = grade(stored.case, result.outcome, result.reply.message, live)
    draft = None
    if blocked_draft(result.llm_confidence, result.outcome, result.draft_answer):
        draft = grade_draft(stored.case, result.draft_answer or "", live)
    return CaseResult(
        case_id=stored.id,
        case=stored.case,
        outcome=result.outcome,
        verdict=graded.verdict,
        answer=result.reply.message,
        problems=graded.problems,
        llm_confidence=result.llm_confidence,
        final_confidence=result.final_confidence,
        draft_answer=result.draft_answer,
        draft=draft,
        failed_checks=tuple(f"{c.name}: {c.detail}" for c in result.checks if not c.passed),
        fallback_reason=result.fallback_reason,
        model=result.model,
    )


@dataclass(frozen=True)
class Evaluation:
    run: EvalRun  # finished
    cases: list[StoredCase]
    results: list[CaseResult]
    totals: dict[str, Any]
    previous: EvalRun | None
    report: str  # Markdown


async def evaluate(
    deps: PipelineDeps,
    runs: EvalRunsRepo,
    *,
    wall_clock: Clock,
    git_sha: str | None = None,
    case_filter: str | None = None,
    pause_s: float = 0.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    progress: Callable[[str], None] = say,
) -> Evaluation:
    """Run, grade and store every selected active case. Raises RefusedError when none match."""
    cases = select_cases(await runs.active_cases(), case_filter)
    if not cases:
        raise RefusedError(
            f"No active evaluation cases match {case_filter!r}."
            if case_filter
            else "No active evaluation cases. Run with --prepare to load data/seed."
        )
    live = await live_values(cases, deps.repos.live_data)
    settings = deps.settings
    pipeline_now = deps.clock.now()
    run = await runs.start_run(
        NewRun(
            started_at=wall_clock.now(),
            model=model_name(settings),
            embedding_model=settings.embedding_model,
            settings={
                **settings.model_dump(mode="json", include=set(RUN_SETTINGS)),
                "pipeline_now": pipeline_now.isoformat(),
                "filter": case_filter,
            },
            git_sha=git_sha,
        )
    )
    results: list[CaseResult] = []
    for i, stored in enumerate(cases):
        if i and pause_s > 0:
            await sleep(pause_s)
        answered = await answer_question(
            stored.case.question,
            session_id=f"eval-{run.id.hex[:12]}-{i}",
            client_hash=None,
            deps=deps,
        )
        result = case_result(stored, answered, live)
        results.append(result)
        await runs.add_result(
            run.id,
            NewResult(
                case_id=stored.id,
                outcome=result.outcome,
                verdict=result.verdict,
                llm_confidence=result.llm_confidence,
                final_confidence=result.final_confidence,
                answer=result.answer,
                notes=result.notes(),
            ),
        )
        progress(f"[{i + 1}/{len(cases)}] {stored.case.slug}: {result.verdict} ({result.outcome})")

    totals = metrics(results)
    previous = await runs.previous_run(run.id)
    finished_at = wall_clock.now()
    await runs.finish_run(run.id, finished_at, totals)
    run = dataclasses.replace(run, finished_at=finished_at, totals=totals)
    tz = ZoneInfo(deps.business.timezone)
    info = ReportInfo(
        day=run.started_at.astimezone(tz).date(),
        model=model_name(settings),
        embedding_model=settings.embedding_model,
        git_sha=git_sha,
        pipeline_now=pipeline_now.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z"),
        filter=case_filter,
    )
    report = render_markdown(info, totals, results, None if previous is None else previous.totals)
    return Evaluation(run, cases, results, totals, previous, report)


async def publish(evaluation: Evaluation, production: EvalRunsRepo) -> tuple[bool, int]:
    """Copy the finished run and its results to the production database, where the admin
    pages read them (docs/accuracy-reports.md "Publishing"). Manual cases are matched by slug;
    cases from approval were copied from production with their ids (#77) and are matched by
    id. Returns (published, results sent); published is False if the run was already there."""
    origin = {c.id: c.origin for c in evaluation.cases}
    rows = [
        PublishedResult(
            case=r.case,
            outcome=r.outcome,
            verdict=r.verdict,
            llm_confidence=r.llm_confidence,
            final_confidence=r.final_confidence,
            answer=r.answer,
            notes=r.notes(),
            case_id=r.case_id if origin.get(r.case_id) == "verified_answer" else None,
        )
        for r in evaluation.results
    ]
    published = await production.publish(evaluation.run, rows)
    return published, len(rows)


def report_path(folder: Path, evaluation: Evaluation, tz: ZoneInfo) -> Path:
    day = evaluation.run.started_at.astimezone(tz).date()
    return folder / f"eval-{day.isoformat()}.md"


def headline(totals: dict[str, Any]) -> str:
    return (
        f"Cases {totals['cases']} · correct {pct(totals['correct_rate'])} · "
        f"safe fallback {pct(totals['safe_fallback_rate'])} · wrong {pct(totals['wrong_rate'])}"
        f" · calibration (final) {pct(totals['calibration_final'])}"
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.reports.eval_runner", description=__doc__.splitlines()[0]
    )
    parser.add_argument(
        "--prepare",
        action="store_true",
        help="migrate, empty and reseed the test database before running",
    )
    parser.add_argument(
        "--cases",
        type=Path,
        default=Path("data/seed/eval_cases.yaml"),
        help="cases file; its folder holds the rest of the seed (used with --prepare)",
    )
    parser.add_argument("--docs", type=Path, default=Path("data/sample-docs"))
    parser.add_argument("--report", type=Path, default=Path("reports"), help="report folder")
    parser.add_argument("--git-sha", help="commit shown in the report")
    parser.add_argument("--filter", help="only cases whose id or category contains this")
    parser.add_argument(
        "--now",
        type=datetime.fromisoformat,
        default=EVAL_NOW,
        help=f"the pipeline's clock, ISO 8601 with offset (default {EVAL_NOW.isoformat()})",
    )
    parser.add_argument(
        "--pause", type=float, default=DEFAULT_PAUSE_S, help="seconds between cases"
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="afterwards, copy the run summary to DATABASE_URL for the admin pages",
    )
    return parser


async def read_approved(settings: Settings) -> list[ApprovedCase] | None:
    """The active cases from approval in DATABASE_URL (one read, nothing written), or None
    without DATABASE_URL (#77)."""
    if settings.database_url is None:
        return None
    production = create_pool(settings.database_url.get_secret_value(), max_size=1)
    await production.open()
    try:
        return await PgEvalCasesRepo(production).approved_cases()
    finally:
        await production.close()


async def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    args = _parser().parse_args(argv)
    settings = settings or Settings()
    try:
        url = evaluation_database_url(settings)
        clock = FrozenClock(args.now)
        business = load_business_config(settings.business_config_path)
        if args.publish and settings.database_url is None:
            raise RefusedError("--publish needs DATABASE_URL (the database the admin reads).")
    except (RefusedError, BusinessConfigError, ValueError) as exc:
        say(exc, error=True)
        return 2

    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as http:
        try:
            embedder = create_embedder(settings, http)
            llm = create_llm(settings, http)
        except ValueError as exc:
            say(f"Evaluation needs real providers: {exc}", error=True)
            return 2
        pool = create_pool(url, max_size=2)
        await pool.open()
        try:
            repos = postgres_repos(pool)
            if args.prepare:
                approved = await read_approved(settings)

                async def migrate() -> list[str]:
                    async with await connect(url) as conn:
                        return await apply(conn, discover())

                async def reset() -> None:
                    async with pool.connection() as conn:
                        await reset_tables(conn)

                await prepare(
                    repos=repos,
                    embedder=embedder,
                    settings=settings,
                    business=business,
                    seed_folder=args.cases.parent,
                    docs_folder=args.docs,
                    migrate=migrate,
                    reset=reset,
                    progress=say,
                    approved=approved,
                )
            deps = PipelineDeps(repos, embedder, llm, clock, settings, business, load_prompt())
            evaluation = await evaluate(
                deps,
                repos.eval_runs,
                wall_clock=SystemClock(),
                git_sha=args.git_sha,
                case_filter=args.filter,
                pause_s=args.pause,
            )
        except (PrepareError, RefusedError, MigrationError, IngestError, EmbeddingError) as exc:
            say(f"Evaluation stopped: {exc}", error=True)
            return 1
        finally:
            await pool.close()

    args.report.mkdir(parents=True, exist_ok=True)
    path = report_path(args.report, evaluation, ZoneInfo(business.timezone))
    path.write_text(evaluation.report, encoding="utf-8")
    say(headline(evaluation.totals))
    say(f"Report: {path} (run {evaluation.run.id})")
    if args.publish and settings.database_url is not None:
        # One insert of the finished run and its results (with --prepare, one read before).
        production = create_pool(settings.database_url.get_secret_value(), max_size=1)
        await production.open()
        try:
            published, sent = await publish(evaluation, PgEvalRunsRepo(production))
        finally:
            await production.close()
        say(f"Published to DATABASE_URL ({sent} results)" if published else "Already published")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    sys.exit(asyncio.run(main()))
