"""Hand-written evaluation cases in `eval_cases` (origin `manual`), upserted by slug.

Cases created by approving a verified answer (origin `verified_answer`) are written by
`repo/review.py` and have no slug; seeding never touches them.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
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


class EvalCasesRepo(Protocol):
    async def seed_manual(self, cases: Sequence[EvalCaseDef]) -> SeedCounts:
        """Make the active manual cases exactly `cases` (unique slugs), in one transaction."""
        ...

    async def manual_cases(self) -> list[tuple[EvalCaseDef, bool]]:
        """Every manual case with its `active` flag, by slug."""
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
