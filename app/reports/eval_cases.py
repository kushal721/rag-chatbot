"""Evaluation cases and seed verified answers from YAML (FR-19, docs/accuracy-reports.md §1).

`data/seed/eval_cases.yaml` holds the hand-written cases (`id` becomes `eval_cases.slug`);
`data/seed/verified_answers.yaml` the verified answers the `verified` category needs. Both are
validated here, without I/O, so a broken file fails in CI rather than in an evaluation run.
Cases created by approving a verified answer (#22) live only in the database.
"""

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, get_args

import yaml

from app.livedata.seed import SeedSet
from app.livedata.service import LiveSnapshot
from app.pipeline.verified import Definitions, placeholders, validate_template
from app.repo.eval_cases import ApprovedCase, EvalCaseDef, ExpectedOutcome
from app.repo.eval_runs import case_label
from app.repo.live_data import LiveFact

EXPECTED_OUTCOMES: tuple[str, ...] = get_args(ExpectedOutcome)

# Category -> minimum number of cases for v1 (docs/accuracy-reports.md §1).
CATEGORY_MINIMUMS: Mapping[str, int] = {
    "docs_fact": 15,
    "live_data": 10,
    "verified": 5,
    "multi_fact": 5,
    "out_of_scope": 10,
    "ambiguous": 5,
    "outdated_trap": 3,
    "manipulation": 4,
    "phrasing": 5,
}
MINIMUM_CASES = 60
CASES_FILE = "eval_cases.yaml"
VERIFIED_FILE = "verified_answers.yaml"
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_CASE_KEYS = {
    "id",
    "question",
    "category",
    "expected_outcome",
    "must_include",
    "must_include_any",
    "must_not_include",
    "live_checks",
}
_CHECK_KEYS = {"dataset", "key", "field"}


class EvalFileError(ValueError):
    """A YAML file that can't be used; the message names the entry and the problem."""


def _strings(entry: Mapping[str, Any], name: str, where: str) -> tuple[str, ...]:
    value = entry.get(name, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise EvalFileError(f"{where}: {name} must be a list of non-empty strings")
    return tuple(v.strip() for v in value)


def _live_checks(entry: Mapping[str, Any], where: str) -> tuple[Mapping[str, str], ...]:
    value = entry.get("live_checks", [])
    if not isinstance(value, list):
        raise EvalFileError(f"{where}: live_checks must be a list")
    checks: list[Mapping[str, str]] = []
    for check in value:
        if (
            not isinstance(check, dict)
            or set(check) != _CHECK_KEYS
            or not all(isinstance(v, str) and v for v in check.values())
        ):
            raise EvalFileError(f"{where}: each live check is {{dataset, key, field}}")
        checks.append({k: check[k] for k in ("dataset", "key", "field")})
    return tuple(checks)


def _case(entry: Any, index: int) -> EvalCaseDef:
    if not isinstance(entry, dict):
        raise EvalFileError(f"case {index}: expected a mapping")
    slug = entry.get("id")
    where = f"case {slug or index}"
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise EvalFileError(f"{where}: id must be lowercase letters, digits and '-'")
    unknown = set(entry) - _CASE_KEYS
    if unknown:
        raise EvalFileError(f"{where}: unknown keys {sorted(unknown)}")
    question = entry.get("question")
    if not isinstance(question, str) or not question.strip():
        raise EvalFileError(f"{where}: question is missing")
    category = entry.get("category")
    if not isinstance(category, str) or category not in CATEGORY_MINIMUMS:
        raise EvalFileError(f"{where}: category must be one of {sorted(CATEGORY_MINIMUMS)}")
    expected = entry.get("expected_outcome")
    if expected not in EXPECTED_OUTCOMES:
        raise EvalFileError(f"{where}: expected_outcome must be one of {EXPECTED_OUTCOMES}")
    case = EvalCaseDef(
        slug=slug,
        question=question.strip(),
        category=category,
        expected_outcome=expected,
        must_include=_strings(entry, "must_include", where),
        must_include_any=_strings(entry, "must_include_any", where),
        must_not_include=_strings(entry, "must_not_include", where),
        live_checks=_live_checks(entry, where),
    )
    if expected == "fallback" and (case.must_include or case.must_include_any or case.live_checks):
        raise EvalFileError(f"{where}: a fallback case can only have must_not_include")
    return case


def _yaml(text: str) -> Any:
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise EvalFileError(f"not valid YAML: {exc}") from None


def load_eval_cases(text: str) -> list[EvalCaseDef]:
    """Parse and validate the cases file. Raises EvalFileError."""
    data = _yaml(text)
    if not isinstance(data, list):
        raise EvalFileError("expected a list of cases")
    cases = [_case(entry, i) for i, entry in enumerate(data, start=1)]
    duplicates = sorted(s for s, n in Counter(c.slug for c in cases).items() if n > 1)
    if duplicates:
        raise EvalFileError(f"duplicate ids: {', '.join(duplicates)}")
    return cases


def coverage_problems(cases: Sequence[EvalCaseDef]) -> list[str]:
    """Where the cases fall short of the v1 minimums (empty = enough)."""
    counts = Counter(c.category for c in cases)
    problems = [
        f"{category}: {counts[category]} of {minimum} cases"
        for category, minimum in CATEGORY_MINIMUMS.items()
        if counts[category] < minimum
    ]
    if len(cases) < MINIMUM_CASES:
        problems.append(f"{len(cases)} of {MINIMUM_CASES} cases in total")
    return problems


def unknown_live_checks(cases: Sequence[EvalCaseDef], snapshot: LiveSnapshot) -> list[str]:
    """Live checks that point at no value in `snapshot` (data set -> key -> row)."""
    problems = []
    for case in cases:
        for check in case.live_checks:
            row = snapshot.get(check["dataset"], {}).get(check["key"])
            if row is None or check["field"] not in row.values:
                where = f"{check['dataset']}.{check['field']}:{check['key']}"
                problems.append(f"case {case.slug}: live check {where} has no value")
    return problems


# --- Seed verified answers -------------------------------------------------------------------


@dataclass(frozen=True)
class VerifiedSeed:
    slug: str
    question: str
    answer_template: str
    review_by: date | None = None
    related_documents: tuple[str, ...] = ()  # document slugs


_VERIFIED_KEYS = {"id", "question", "answer_template", "review_by", "related_documents"}


def _verified(entry: Any, index: int) -> VerifiedSeed:
    if not isinstance(entry, dict):
        raise EvalFileError(f"verified answer {index}: expected a mapping")
    slug = entry.get("id")
    where = f"verified answer {slug or index}"
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise EvalFileError(f"{where}: id must be lowercase letters, digits and '-'")
    unknown = set(entry) - _VERIFIED_KEYS
    if unknown:
        raise EvalFileError(f"{where}: unknown keys {sorted(unknown)}")
    question, template = entry.get("question"), entry.get("answer_template")
    if not isinstance(question, str) or not question.strip():
        raise EvalFileError(f"{where}: question is missing")
    if not isinstance(template, str) or not template.strip():
        raise EvalFileError(f"{where}: answer_template is missing")
    review_by = entry.get("review_by")
    if review_by is not None and not isinstance(review_by, date):
        raise EvalFileError(f"{where}: review_by must be a date (YYYY-MM-DD)")
    return VerifiedSeed(
        slug=slug,
        question=question.strip(),
        answer_template=" ".join(template.split()),
        review_by=review_by,
        related_documents=_strings(entry, "related_documents", where),
    )


def load_verified_answers(text: str) -> list[VerifiedSeed]:
    """Parse the seed verified answers. Templates are checked against live data separately
    (`validate_template`), since that needs the data. Raises EvalFileError."""
    data = _yaml(text)
    if not isinstance(data, list):
        raise EvalFileError("expected a list of verified answers")
    answers = [_verified(entry, i) for i, entry in enumerate(data, start=1)]
    duplicates = sorted(s for s, n in Counter(a.slug for a in answers).items() if n > 1)
    if duplicates:
        raise EvalFileError(f"duplicate ids: {', '.join(duplicates)}")
    return answers


def template_checks(answer: VerifiedSeed) -> list[dict[str, str]]:
    """The live checks of an answer's placeholders, as approval would create them."""
    seen: dict[str, dict[str, str]] = {}
    for p in placeholders(answer.answer_template):
        seen.setdefault(p.fact_id, {"dataset": p.dataset, "key": p.key, "field": p.field})
    return list(seen.values())


def template_problems(
    answers: Sequence[VerifiedSeed],
    snapshot: LiveSnapshot,
    entities: Mapping[str, Sequence[str]],
    definitions: Definitions,
) -> list[str]:
    """What would stop each template being approved (answer-pipeline.md §6)."""
    return [
        f"verified answer {a.slug}: {issue.text!r}: {issue.message}"
        for a in answers
        for issue in validate_template(
            a.answer_template, a.question, snapshot, [], entities, definitions
        )
    ]


def seed_problems(
    cases: Sequence[EvalCaseDef],
    answers: Sequence[VerifiedSeed],
    snapshot: LiveSnapshot,
    entities: Mapping[str, Sequence[str]],
    definitions: Definitions,
) -> list[str]:
    """Everything wrong with the seed files taken together (empty = ready to seed)."""
    return [
        *coverage_problems(cases),
        *unknown_live_checks(cases, snapshot),
        *template_problems(answers, snapshot, entities, definitions),
    ]


# --- The seed folder ---------------------------------------------------------------------------

_SEEDED_AT = datetime(2000, 1, 1, tzinfo=UTC)  # templates are checked by value only


def seed_snapshot(sets: Sequence[SeedSet]) -> LiveSnapshot:
    """The seed live data as a snapshot, for checking live checks and templates."""
    return {
        s.definition.name: {
            key: LiveFact(key, values, _SEEDED_AT, "seed") for key, values in s.rows
        }
        for s in sets
    }


def approved_problems(
    case: ApprovedCase,
    snapshot: LiveSnapshot,
    entities: Mapping[str, Sequence[str]],
    definitions: Definitions,
) -> list[str]:
    """Why a case from approval can't run on the test database (its live checks or its
    verified answer's placeholders point at values the seed live data doesn't have, #77)."""
    label = case_label(case.case_id, None)
    as_case = EvalCaseDef(
        label, case.question, "verified", case.expected_outcome, live_checks=case.live_checks
    )
    answer = VerifiedSeed(label, case.answer_question, case.answer_template, case.review_by)
    return [
        *unknown_live_checks([as_case], snapshot),
        *template_problems([answer], snapshot, entities, definitions),
    ]


def _read(path: Path) -> str:
    if not path.is_file():
        raise EvalFileError(f"{path} not found")
    return path.read_text(encoding="utf-8")


def load_eval_seed(
    folder: Path, sets: Sequence[SeedSet], entities: Mapping[str, Sequence[str]]
) -> tuple[list[EvalCaseDef], list[VerifiedSeed]]:
    """Read `eval_cases.yaml` and `verified_answers.yaml` from `folder` and check them against
    the seed live data `sets`. Raises EvalFileError listing every problem found."""
    cases = load_eval_cases(_read(folder / CASES_FILE))
    answers = load_verified_answers(_read(folder / VERIFIED_FILE))
    problems = seed_problems(
        cases,
        answers,
        seed_snapshot(sets),
        entities,
        {s.definition.name: s.definition for s in sets},
    )
    if problems:
        raise EvalFileError("\n".join(["The evaluation seed has problems:", *problems]))
    return cases, answers
