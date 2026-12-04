"""Hand-written evaluation cases in `eval_cases` (origin `manual`), upserted by slug.

Cases created by approving a verified answer (origin `verified_answer`) are written by
`repo/review.py` and have no slug; seeding never touches them. The evaluation's `--prepare`
reads them from production (`approved_cases`) and copies them into the test database with
the same ids (`import_approved`, #77).
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal, Protocol

from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

ExpectedOutcome = Literal["answer", "fallback", "clarify"]


@dataclass(frozen=True)
class EvalCaseDef:
    slug: str
    question: str
    category: str
    expected_outcome: ExpectedOutcome
    must_include: tuple[str, ...] = ()
    must_include_any: tuple[str, ...] = ()
    must_not_include: tuple[str, ...] = ()
    live_checks: tuple[Mapping[str, str], ...] = field(default=())  # {dataset, key, field}


@dataclass(frozen=True)
class SeedCounts:
    added: int = 0
    changed: int = 0  # edited, or active again
    unchanged: int = 0
    retired: int = 0  # manual cases no longer in the file: kept, with their runs, but inactive


@dataclass(frozen=True)
class ApprovedCase:
    """An active case from approval with its active verified answer (read from production)."""

    case_id: uuid.UUID
    question: str
    expected_outcome: ExpectedOutcome
    live_checks: tuple[Mapping[str, str], ...]
    answer_question: str
    answer_template: str
    review_by: date | None = None
    related_documents: tuple[str, ...] = ()  # document slugs


class EvalCasesRepo(Protocol):
    async def seed_manual(self, cases: Sequence[EvalCaseDef]) -> SeedCounts:
        """Make the active manual cases exactly `cases` (unique slugs), in one transaction."""
        ...

    async def manual_cases(self) -> list[tuple[EvalCaseDef, bool]]:
        """Every manual case with its `active` flag, by slug."""
        ...

    async def approved_cases(self) -> list[ApprovedCase]:
        """Active cases from approval whose verified answer is active, oldest first."""
        ...

    async def import_approved(
        self, items: Sequence[tuple[ApprovedCase, uuid.UUID]]
    ) -> tuple[int, int]:
        """Make the active cases from approval exactly `items` (case, the id of its verified
        answer here), keeping each case's id, in one transaction. Returns (imported,
        deactivated)."""
        ...


_SELECT = """
    select slug, active, question, category, expected_outcome,
           must_include, must_include_any, must_not_include, live_checks
    from eval_cases
    where origin = 'manual' and slug is not null
"""


def _from_row(row: Mapping[str, Any]) -> EvalCaseDef:
    return EvalCaseDef(
        slug=row["slug"],
        question=row["question"],
        category=row["category"] or "",
        expected_outcome=row["expected_outcome"],
        must_include=tuple(row["must_include"]),
        must_include_any=tuple(row["must_include_any"]),
        must_not_include=tuple(row["must_not_include"]),
        live_checks=tuple(dict(c) for c in row["live_checks"]),
    )


def _params(case: EvalCaseDef) -> tuple[Any, ...]:
    return (
        case.question,
        case.category,
        case.expected_outcome,
        list(case.must_include),
        list(case.must_include_any),
        list(case.must_not_include),
        Jsonb([dict(c) for c in case.live_checks]),
    )


class PgEvalCasesRepo:
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> None:
        self._pool = pool

    async def seed_manual(self, cases: Sequence[EvalCaseDef]) -> SeedCounts:
        added = changed = unchanged = 0
        async with self._pool.connection() as conn, conn.transaction():
            cur = await conn.execute(_SELECT + " for update")
            current = {row["slug"]: row for row in await cur.fetchall()}
            for case in cases:
                row = current.get(case.slug)
                if row is None:
                    await conn.execute(
                        """
                        insert into eval_cases
                          (question, category, expected_outcome, must_include,
                           must_include_any, must_not_include, live_checks, slug, origin)
                        values (%s, %s, %s, %s, %s, %s, %s, %s, 'manual')
                        """,
                        (*_params(case), case.slug),
                    )
                    added += 1
                elif row["active"] and _from_row(row) == case:
                    unchanged += 1
                else:
                    await conn.execute(
                        """
                        update eval_cases set
                          question = %s, category = %s, expected_outcome = %s,
                          must_include = %s, must_include_any = %s, must_not_include = %s,
                          live_checks = %s, active = true
                        where slug = %s
                        """,
                        (*_params(case), case.slug),
                    )
                    changed += 1
            wanted = {c.slug for c in cases}
            gone = sorted(s for s, row in current.items() if row["active"] and s not in wanted)
            if gone:
                await conn.execute(
                    "update eval_cases set active = false"
                    " where origin = 'manual' and slug = any(%s)",
                    (gone,),
                )
        return SeedCounts(added, changed, unchanged, len(gone))

    async def manual_cases(self) -> list[tuple[EvalCaseDef, bool]]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(_SELECT + " order by slug")
            rows = await cur.fetchall()
        return [(_from_row(row), row["active"]) for row in rows]

    async def approved_cases(self) -> list[ApprovedCase]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                select c.id, c.question, c.expected_outcome, c.live_checks,
                       v.question as answer_question, v.answer_template, v.review_by,
                       array(select distinct d.slug from documents d
                             where d.id = any(v.related_document_ids)
                             order by d.slug) as related
                from eval_cases c join verified_answers v on v.id = c.verified_answer_id
                where c.origin = 'verified_answer' and c.active and v.status = 'active'
                order by c.created_at, c.id
                """
            )
            rows = await cur.fetchall()
        return [
            ApprovedCase(
                case_id=row["id"],
                question=row["question"],
                expected_outcome=row["expected_outcome"],
                live_checks=tuple(dict(c) for c in row["live_checks"]),
                answer_question=row["answer_question"],
                answer_template=row["answer_template"],
                review_by=row["review_by"],
                related_documents=tuple(row["related"]),
            )
            for row in rows
        ]

    async def import_approved(
        self, items: Sequence[tuple[ApprovedCase, uuid.UUID]]
    ) -> tuple[int, int]:
        async with self._pool.connection() as conn, conn.transaction():
            for case, verified_id in items:
                await conn.execute(
                    """
                    insert into eval_cases
                      (id, question, category, expected_outcome, live_checks, origin,
                       verified_answer_id, active)
                    values (%s, %s, 'verified', %s, %s, 'verified_answer', %s, true)
                    on conflict (id) do update set
                      question = excluded.question, expected_outcome = excluded.expected_outcome,
                      live_checks = excluded.live_checks,
                      verified_answer_id = excluded.verified_answer_id, active = true
                    """,
                    (
                        case.case_id,
                        case.question,
                        case.expected_outcome,
                        Jsonb([dict(c) for c in case.live_checks]),
                        verified_id,
                    ),
                )
            cur = await conn.execute(
                """
                update eval_cases set active = false
                where origin = 'verified_answer' and active and not (id = any(%s))
                """,
                ([c.case_id for c, _ in items],),
            )
            deactivated = cur.rowcount
        return len(items), deactivated
