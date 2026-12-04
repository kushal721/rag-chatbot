"""Evaluation runs and results (`eval_runs`, `eval_results`), the cases a run uses, and the
test database reset of the runner's `--prepare` (docs/accuracy-reports.md §1)."""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.repo.eval_cases import EvalCaseDef

Origin = Literal["manual", "verified_answer"]

# Tables `reset_for_evaluation` keeps; every other table is emptied.
KEPT_TABLES = ("schema_migrations", "eval_cases", "eval_runs", "eval_results")


@dataclass(frozen=True)
class StoredCase:
    id: uuid.UUID
    origin: Origin
    case: EvalCaseDef  # cases from approval have no slug: "verified-<first 8 of id>"


@dataclass(frozen=True)
class NewRun:
    started_at: datetime
    model: str
    embedding_model: str
    settings: Mapping[str, Any]  # thresholds and the clock the run used
    git_sha: str | None = None


@dataclass(frozen=True)
class EvalRun:
    id: uuid.UUID
    started_at: datetime
    finished_at: datetime | None
    model: str | None
    embedding_model: str | None
    settings: Mapping[str, Any]
    git_sha: str | None
    totals: Mapping[str, Any] | None  # set when the run finished


@dataclass(frozen=True)
class NewResult:
    case_id: uuid.UUID
    outcome: str
    verdict: str
    llm_confidence: int | None
    final_confidence: int | None
    answer: str | None
    notes: str | None


@dataclass(frozen=True)
class RunResult:
    case_id: uuid.UUID
    slug: str | None
    question: str
    category: str | None
    expected_outcome: str
    outcome: str | None
    verdict: str
    llm_confidence: int | None
    final_confidence: int | None
    answer: str | None
    notes: str | None


@dataclass(frozen=True)
class PublishedResult:
    """A result copied to the production database, with its case (matched there by slug)."""

    case: EvalCaseDef
    outcome: str
    verdict: str
    llm_confidence: int | None
    final_confidence: int | None
    answer: str | None
    notes: str | None
    # A case from approval, copied from production with its id (#77): matched by this id,
    # never added; left out if production no longer has it.
    case_id: uuid.UUID | None = None


class EvalRunsRepo(Protocol):
    async def active_cases(self) -> list[StoredCase]:
        """Every active case (manual and from approval), manual ones first, by slug."""
        ...

    async def start_run(self, run: NewRun) -> EvalRun: ...

    async def add_result(self, run_id: uuid.UUID, result: NewResult) -> None: ...

    async def finish_run(
        self, run_id: uuid.UUID, finished_at: datetime, totals: Mapping[str, Any]
    ) -> None: ...

    async def list_runs(self, *, limit: int, offset: int) -> tuple[list[EvalRun], int]:
        """Newest first, with the total number of runs."""
        ...

    async def get_run(self, run_id: uuid.UUID) -> EvalRun | None: ...

    async def previous_run(self, run_id: uuid.UUID) -> EvalRun | None:
        """The latest finished run that started before `run_id`."""
        ...

    async def results(self, run_id: uuid.UUID) -> list[RunResult]:
        """A run's results: wrong first, then safe fallbacks, then correct; by category."""
        ...

    async def publish(self, run: EvalRun, results: Sequence[PublishedResult]) -> bool:
        """Copy a finished run from the test database (same id), in one transaction. Cases are
        matched by slug (a missing one is added as a manual case), cases from approval by
        `case_id` (left out if missing). False if already there."""
        ...


def case_label(case_id: uuid.UUID, slug: str | None) -> str:
    return slug or f"verified-{case_id.hex[:8]}"


def _case(row: Mapping[str, Any]) -> StoredCase:
    return StoredCase(
        id=row["id"],
        origin=row["origin"],
        case=EvalCaseDef(
            slug=case_label(row["id"], row["slug"]),
            question=row["question"],
            category=row["category"] or "verified",
            expected_outcome=row["expected_outcome"],
            must_include=tuple(row["must_include"]),
            must_include_any=tuple(row["must_include_any"]),
            must_not_include=tuple(row["must_not_include"]),
            live_checks=tuple(dict(c) for c in row["live_checks"]),
        ),
    )


def _run(row: Mapping[str, Any]) -> EvalRun:
    return EvalRun(
        id=row["id"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        model=row["model"],
        embedding_model=row["embedding_model"],
        settings=row["settings"] or {},
        git_sha=row["git_sha"],
        totals=row["totals"],
    )


class PgEvalRunsRepo:
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> None:
        self._pool = pool

    async def active_cases(self) -> list[StoredCase]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, origin, slug, question, category, expected_outcome,
                       must_include, must_include_any, must_not_include, live_checks
                from eval_cases
                where active
                order by origin = 'verified_answer', slug, created_at, id
                """
            )
            rows = await cur.fetchall()
        return [_case(row) for row in rows]

    async def start_run(self, run: NewRun) -> EvalRun:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                insert into eval_runs (started_at, model, embedding_model, settings, git_sha)
                values (%s, %s, %s, %s, %s)
                returning id, started_at, finished_at, model, embedding_model, settings,
                          git_sha, totals
                """,
                (
                    run.started_at,
                    run.model,
                    run.embedding_model,
                    Jsonb(dict(run.settings)),
                    run.git_sha,
                ),
            )
            row = await cur.fetchone()
        if row is None:  # pragma: no cover - insert ... returning always returns the row
            raise RuntimeError("eval run insert returned nothing")
        return _run(row)

    async def add_result(self, run_id: uuid.UUID, result: NewResult) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                """
                insert into eval_results
                  (run_id, case_id, outcome, verdict, llm_confidence, final_confidence,
                   answer, notes)
                values (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    run_id,
                    result.case_id,
                    result.outcome,
                    result.verdict,
                    result.llm_confidence,
                    result.final_confidence,
                    result.answer,
                    result.notes,
                ),
            )

    async def finish_run(
        self, run_id: uuid.UUID, finished_at: datetime, totals: Mapping[str, Any]
    ) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "update eval_runs set finished_at = %s, totals = %s where id = %s",
                (finished_at, Jsonb(dict(totals)), run_id),
            )

    async def list_runs(self, *, limit: int, offset: int) -> tuple[list[EvalRun], int]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, started_at, finished_at, model, embedding_model, settings, git_sha,
                       totals
                from eval_runs
                order by started_at desc, id
                limit %s offset %s
                """,
                (limit, offset),
            )
            rows = await cur.fetchall()
            count = await conn.execute("select count(*) as n from eval_runs")
            total = await count.fetchone()
        return [_run(row) for row in rows], 0 if total is None else int(total["n"])

    async def get_run(self, run_id: uuid.UUID) -> EvalRun | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select id, started_at, finished_at, model, embedding_model, settings, git_sha,
                       totals
                from eval_runs where id = %s
                """,
                (run_id,),
            )
            row = await cur.fetchone()
        return None if row is None else _run(row)

    async def previous_run(self, run_id: uuid.UUID) -> EvalRun | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select p.id, p.started_at, p.finished_at, p.model, p.embedding_model, p.settings,
                       p.git_sha, p.totals
                from eval_runs p, eval_runs r
                where r.id = %s and p.id <> r.id and p.finished_at is not null
                  and p.started_at < r.started_at
                order by p.started_at desc
                limit 1
                """,
                (run_id,),
            )
            row = await cur.fetchone()
        return None if row is None else _run(row)

    async def results(self, run_id: uuid.UUID) -> list[RunResult]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select r.case_id, c.slug, c.question, c.category, c.expected_outcome,
                       r.outcome, r.verdict, r.llm_confidence, r.final_confidence, r.answer,
                       r.notes
                from eval_results r join eval_cases c on c.id = r.case_id
                where r.run_id = %s
                order by array_position(array['wrong', 'safe_fallback', 'correct'], r.verdict),
                         c.category, c.slug, r.id
                """,
                (run_id,),
            )
            rows = await cur.fetchall()
        return [
            RunResult(
                case_id=row["case_id"],
                slug=row["slug"],
                question=row["question"],
                category=row["category"],
                expected_outcome=row["expected_outcome"],
                outcome=row["outcome"],
                verdict=row["verdict"],
                llm_confidence=row["llm_confidence"],
                final_confidence=row["final_confidence"],
                answer=row["answer"],
                notes=row["notes"],
            )
            for row in rows
        ]

    async def publish(self, run: EvalRun, results: Sequence[PublishedResult]) -> bool:
        async with self._pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """
                insert into eval_runs
                  (id, started_at, finished_at, model, embedding_model, settings, git_sha, totals)
                values (%s, %s, %s, %s, %s, %s, %s, %s)
                on conflict (id) do nothing
                returning id
                """,
                (
                    run.id,
                    run.started_at,
                    run.finished_at,
                    run.model,
                    run.embedding_model,
                    Jsonb(dict(run.settings)),
                    run.git_sha,
                    None if run.totals is None else Jsonb(dict(run.totals)),
                ),
            )
            if await cur.fetchone() is None:
                return False
            for result in results:
                case = result.case
                if result.case_id is not None:
                    found = await conn.execute(
                        "select id from eval_cases where id = %s and origin = 'verified_answer'",
                        (result.case_id,),
                    )
                    row = await found.fetchone()
                    if row is None:
                        continue
                else:
                    found = await conn.execute(
                        "select id from eval_cases where slug = %s", (case.slug,)
                    )
                    row = await found.fetchone()
                if row is None:
                    found = await conn.execute(
                        """
                        insert into eval_cases
                          (question, category, expected_outcome, must_include,
                           must_include_any, must_not_include, live_checks, slug, origin)
                        values (%s, %s, %s, %s, %s, %s, %s, %s, 'manual')
                        returning id
                        """,
                        (*_case_params(case), case.slug),
                    )
                    row = await found.fetchone()
                if row is None:  # pragma: no cover - insert ... returning always returns the row
                    raise RuntimeError("eval case insert returned nothing")
                await conn.execute(
                    """
                    insert into eval_results
                      (run_id, case_id, outcome, verdict, llm_confidence, final_confidence,
                       answer, notes)
                    values (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        run.id,
                        row["id"],
                        result.outcome,
                        result.verdict,
                        result.llm_confidence,
                        result.final_confidence,
                        result.answer,
                        result.notes,
                    ),
                )
        return True


def _case_params(case: EvalCaseDef) -> tuple[Any, ...]:
    return (
        case.question,
        case.category,
        case.expected_outcome,
        list(case.must_include),
        list(case.must_include_any),
        list(case.must_not_include),
        Jsonb([dict(c) for c in case.live_checks]),
    )


# Order matters: rows that others point at go last. Foreign keys to these tables are either
# "on delete set null" or point from tables deleted earlier.
_RESET_STATEMENTS: Sequence[str] = (
    "delete from review_actions",
    "delete from question_log",
    "delete from verified_answers",
    "delete from question_groups",
    "delete from chunks",
    "delete from documents",
    "delete from live_datasets",  # cascades to live_facts, live_fact_history, sheet_sync_log
    "delete from settings",
)


async def reset_for_evaluation(conn: AsyncConnection[DictRow]) -> None:
    """Empty every table except KEPT_TABLES, in one transaction. Only for the test database:
    the runner refuses any other (eval_runner.evaluation_database_url)."""
    async with conn.transaction():
        for statement in _RESET_STATEMENTS:
            await conn.execute(statement)
