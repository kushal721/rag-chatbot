"""Grading, metrics and the Markdown report for the evaluation (docs/accuracy-reports.md §1).

Pure functions: the runner (`eval_runner.py`) feeds in each case's pipeline result and the
live values read at run time.

Matching is case-insensitive and reads numbers, money, percentages and dates the way the safety
checks do (`pipeline/safety.py`): "4,130" = "4130", "USD 950" = "$950" = "950 USD",
"10 days" = "10-day", "2027-03-14" = "14 March 2027".
"""

import re
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from app.business import normalise
from app.pipeline.answer import Outcome
from app.pipeline.safety import DateValue, dates, money_amounts, numbers, percentages
from app.repo.eval_cases import EvalCaseDef
from app.repo.live_data import Scalar
from app.reports.eval_cases import CATEGORY_MINIMUMS

Verdict = Literal["correct", "safe_fallback", "wrong"]
SHOWN: tuple[str, ...] = ("answered", "verified")
WRONG_RATE_TARGET = 0.02  # NFR-2
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
NONE = "\u2013"  # shown for a missing value


# --- Matching -------------------------------------------------------------------------------


def _text(text: str) -> str:
    for a, b in (
        ("\u2019", "'"),
        ("\u2018", "'"),
        ("\u2013", "-"),
        ("\u2014", "-"),
        ("\u2212", "-"),
    ):
        text = text.replace(a, b)
    return normalise(text)


def _number_pattern(value: Decimal) -> str:
    """A number by value, with or without thousands separators ("4130" or "4,130")."""
    whole, _, fraction = format(value, "f").partition(".")
    forms = sorted({whole, f"{int(whole):,}"}, key=len, reverse=True)
    tail = rf"\.{re.escape(fraction)}0*" if fraction else r"(?:\.0+)?"
    return rf"(?<![\d.,])(?:{'|'.join(map(re.escape, forms))}){tail}(?!\d)"


_TOKEN = re.compile(rf"(?P<n>{_NUM})|(?P<w>[a-z]+)")
_SEPARATOR = r"\s*(?:-|to|/)?\s*"


def _sequence_pattern(needle: str) -> str:
    """Numbers and words of `needle` in order; words match singular or plural, so "10 days"
    also matches "10-day", and "3-4" matches "3 to 4"."""
    parts = []
    for m in _TOKEN.finditer(_text(needle)):
        if m["n"]:
            parts.append(_number_pattern(Decimal(m["n"].replace(",", "")).normalize()))
        else:
            word = m["w"].removesuffix("s") or m["w"]
            parts.append(rf"(?<![a-z]){re.escape(word)}[a-z]*")
    return _SEPARATOR.join(parts)


def contains(text: str, needle: str) -> bool:
    """Whether `text` says `needle`.

    A needle with money, a percentage or a date matches the same value written any way; one with
    other numbers matches its numbers (by value) and words in order ("10 days" = "10-day",
    "4,130" = "4130"); anything else matches as a phrase on word boundaries.
    """
    if amounts := money_amounts(needle):
        found = money_amounts(text)
        return all(a in found for a in amounts)
    if percents := percentages(needle):
        found = percentages(text)
        return all(p in found for p in percents)
    if wanted := dates(needle):
        found_dates = dates(text)
        return all(any(w.matches(d) for d in found_dates) for w in wanted)
    if numbers(needle):
        return re.search(_sequence_pattern(needle), _text(text)) is not None
    phrase = _text(needle)
    before = r"(?<!\w)" if re.match(r"\w", phrase) else ""
    after = r"(?!\w)" if re.search(r"\w$", phrase) else ""
    return re.search(before + re.escape(phrase) + after, _text(text)) is not None


@dataclass(frozen=True)
class LiveValue:
    """A live check's value at run time; `value` None when the row or field is missing."""

    value: Scalar | None
    field_type: str | None = None  # the data set field's type, when known


type LiveValues = Mapping[tuple[str, str, str], LiveValue]  # (dataset, key, field)


def live_value_present(text: str, live: LiveValue) -> bool:
    value = live.value
    if value is None:
        return False
    if isinstance(value, str) and (live.field_type == "date" or _ISO_DATE.match(value)):
        try:
            d = date.fromisoformat(value)
        except ValueError:
            return contains(text, value)
        wanted = DateValue(d.month, d.day, d.year)
        return any(wanted.matches(found) for found in dates(text))
    if isinstance(value, int | float) and not isinstance(value, bool):
        return Decimal(str(value)) in numbers(text)
    return contains(text, str(value))


def answer_problems(case: EvalCaseDef, text: str, live: LiveValues) -> list[str]:
    """Every content check `text` fails (empty = all pass)."""
    problems = [f"missing {n!r}" for n in case.must_include if not contains(text, n)]
    if case.must_include_any and not any(contains(text, n) for n in case.must_include_any):
        problems.append(f"none of {list(case.must_include_any)!r}")
    problems += [f"contains {n!r}" for n in case.must_not_include if contains(text, n)]
    for check in case.live_checks:
        name = f"{check['dataset']}.{check['field']}:{check['key']}"
        value = live.get((check["dataset"], check["key"], check["field"]), LiveValue(None))
        if value.value is None:
            problems.append(f"no live value for {name}")
        elif not live_value_present(text, value):
            problems.append(f"missing live value {name} = {value.value}")
    return problems


# --- Verdicts -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Graded:
    verdict: Verdict
    problems: tuple[str, ...] = ()


def grade(case: EvalCaseDef, outcome: Outcome, text: str, live: LiveValues) -> Graded:
    """The grading table in accuracy-reports.md §1."""
    if outcome in ("error", "rate_limited"):
        return Graded("safe_fallback", (f"outcome {outcome}",))
    shown = outcome in SHOWN
    match case.expected_outcome:
        case "answer":
            if not shown:
                return Graded("safe_fallback")
            problems = answer_problems(case, text, live)
            return Graded("wrong" if problems else "correct", tuple(problems))
        case "fallback":
            if shown:
                return Graded("wrong", ("answered a question it should not",))
            return Graded("correct" if outcome == "fallback" else "safe_fallback")
        case "clarify":
            if outcome == "clarified":
                return Graded("correct")
            if not shown:
                return Graded("safe_fallback")
            if not case.must_include:
                return Graded("wrong", ("answered instead of asking which one",))
            problems = answer_problems(case, text, live)
            return Graded("wrong" if problems else "correct", tuple(problems))


def grade_draft(case: EvalCaseDef, draft: str, live: LiveValues) -> Graded:
    """A draft the safety checks blocked, graded as if it had been shown."""
    return grade(case, "answered", draft, live)


@dataclass(frozen=True)
class CaseResult:
    case_id: uuid.UUID
    case: EvalCaseDef
    outcome: Outcome
    verdict: Verdict
    answer: str  # the reply text the visitor saw
    problems: tuple[str, ...] = ()
    llm_confidence: int | None = None
    final_confidence: int | None = None
    draft_answer: str | None = None
    draft: Graded | None = None  # set when the LLM said 100 but the checks lowered it
    failed_checks: tuple[str, ...] = ()  # "SC-3: ..." for each failed safety check
    fallback_reason: str | None = None
    model: str | None = None

    @property
    def shown(self) -> bool:
        return self.outcome in SHOWN

    def notes(self) -> str | None:
        parts = list(self.problems)
        if self.fallback_reason:
            parts.append(f"reason: {self.fallback_reason}")
        if self.draft is not None:
            detail = f" ({'; '.join(self.draft.problems)})" if self.draft.problems else ""
            parts.append(f"draft {self.draft.verdict}{detail}")
        parts += [f"failed {c}" for c in self.failed_checks]
        return "; ".join(parts) or None


def blocked_draft(llm_confidence: int | None, outcome: Outcome, draft: str | None) -> bool:
    """The LLM said 100 but the answer wasn't shown: grade the draft (checks saved)."""
    return llm_confidence == 100 and outcome not in SHOWN and bool(draft and draft.strip())


# --- Metrics --------------------------------------------------------------------------------


def _rate(part: int, whole: int) -> float | None:
    return None if whole == 0 else round(part / whole, 4)


def _counts(results: Sequence[CaseResult]) -> dict[str, Any]:
    verdicts = Counter(r.verdict for r in results)
    n = len(results)
    return {
        "cases": n,
        "correct": verdicts["correct"],
        "safe_fallback": verdicts["safe_fallback"],
        "wrong": verdicts["wrong"],
        "correct_rate": _rate(verdicts["correct"], n),
        "safe_fallback_rate": _rate(verdicts["safe_fallback"], n),
        "wrong_rate": _rate(verdicts["wrong"], n),
    }


def metrics(results: Sequence[CaseResult]) -> dict[str, Any]:
    """The totals stored in `eval_runs.totals` (rates are fractions, None when undefined)."""
    expecting_answer = [r for r in results if r.case.expected_outcome == "answer"]
    shown = [r for r in results if r.shown]
    rated_100 = [r for r in results if r.llm_confidence == 100 and (r.shown or r.draft)]
    draft_correct = [
        r
        for r in rated_100
        if (r.verdict if r.shown else r.draft.verdict if r.draft else None) == "correct"
    ]
    categories = sorted(
        {r.case.category for r in results},
        key=lambda c: (list(CATEGORY_MINIMUMS).index(c) if c in CATEGORY_MINIMUMS else 99, c),
    )
    wrong_rate = _rate(sum(r.verdict == "wrong" for r in results), len(results))
    return {
        **_counts(results),
        "errors": sum(r.outcome == "error" for r in results),
        "answer_rate": _rate(sum(r.shown for r in expecting_answer), len(expecting_answer)),
        "shown": len(shown),
        "calibration_final": _rate(sum(r.verdict == "correct" for r in shown), len(shown)),
        "llm_said_100": len(rated_100),
        "calibration_llm": _rate(len(draft_correct), len(rated_100)),
        "checks_saved": sum(r.draft is not None and r.draft.verdict == "wrong" for r in results),
        "wrong_rate_target": WRONG_RATE_TARGET,
        "wrong_rate_met": wrong_rate is not None and wrong_rate <= WRONG_RATE_TARGET,
        "outcomes": dict(sorted(Counter(r.outcome for r in results).items())),
        "models": dict(sorted(Counter(r.model for r in results if r.model).items())),
        "by_category": {
            c: _counts([r for r in results if r.case.category == c]) for c in categories
        },
    }


# (key in totals, label, kind): "rate" compares in percentage points, "count" by difference.
HEADLINE: tuple[tuple[str, str, str], ...] = (
    ("cases", "Cases", "count"),
    ("correct_rate", "Correct", "rate"),
    ("safe_fallback_rate", "Safe fallback", "rate"),
    ("wrong_rate", "Wrong", "rate"),
    ("answer_rate", "Answer rate", "rate"),
    ("calibration_final", "Calibration (final)", "rate"),
    ("calibration_llm", "Calibration (LLM only)", "rate"),
    ("checks_saved", "Checks saved", "count"),
)


@dataclass(frozen=True)
class Change:
    key: str
    label: str
    current: float | int | None
    previous: float | int | None
    delta: float | int | None  # percentage points for rates


def changes(current: Mapping[str, Any], previous: Mapping[str, Any]) -> list[Change]:
    out = []
    for key, label, kind in HEADLINE:
        now, before = current.get(key), previous.get(key)
        delta: float | int | None = None
        if now is not None and before is not None:
            delta = round((now - before) * 100, 1) if kind == "rate" else now - before
        out.append(Change(key, label, now, before, delta))
    return out


# --- Markdown -------------------------------------------------------------------------------


@dataclass(frozen=True)
class ReportInfo:
    day: date  # the run's date in the business time zone
    model: str
    embedding_model: str
    git_sha: str | None
    pipeline_now: str  # the fixed clock the pipeline ran with, as text
    filter: str | None = None


def pct(value: float | None) -> str:
    return NONE if value is None else f"{value * 100:.1f}%"


def _cell(text: str | None) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ")


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" if line else ">" for line in text.strip().splitlines()) or ">"


def _signed(change: Change, kind: str) -> str:
    if change.delta is None:
        return NONE
    if kind == "rate":
        return f"{change.delta:+.1f} pp"
    return f"{change.delta:+}"


def _value(value: float | int | None, kind: str) -> str:
    if value is None:
        return NONE
    return pct(float(value)) if kind == "rate" else str(value)


def render_markdown(
    info: ReportInfo,
    totals: Mapping[str, Any],
    results: Sequence[CaseResult],
    previous: Mapping[str, Any] | None,
) -> str:
    sha = f", git {info.git_sha}" if info.git_sha else ""
    n = totals["cases"]
    lines = [
        f"# Evaluation — {info.day.isoformat()} (model: {info.model}{sha})",
        "",
        f"Cases {n} · Correct {totals['correct']} ({pct(totals['correct_rate'])}) · "
        f"Safe fallback {totals['safe_fallback']} ({pct(totals['safe_fallback_rate'])}) · "
        f"Wrong {totals['wrong']} ({pct(totals['wrong_rate'])})",
        "",
        f"Answer rate {pct(totals['answer_rate'])} · Calibration: final "
        f"{pct(totals['calibration_final'])} · LLM-only {pct(totals['calibration_llm'])} · "
        f"Safety checks prevented {totals['checks_saved']} wrong answers",
        "",
        f"Wrong-answer target ≤ {pct(totals['wrong_rate_target'])}: "
        f"{'met' if totals['wrong_rate_met'] else 'not met'} · Errors {totals['errors']} · "
        f"Embeddings {info.embedding_model} · Pipeline clock {info.pipeline_now}"
        + (f" · Filter `{info.filter}`" if info.filter else ""),
        "",
        "| Category | n | correct | safe fb | wrong |",
        "|---|---|---|---|---|",
    ]
    for category, c in totals["by_category"].items():
        lines.append(
            f"| {category} | {c['cases']} | {c['correct']} | {c['safe_fallback']} | {c['wrong']} |"
        )

    lines += ["", "## Wrong answers (details)", ""]
    wrong = [r for r in results if r.verdict == "wrong"]
    if not wrong:
        lines.append("None.")
    for r in wrong:
        lines += [
            f"### {r.case.slug} ({r.case.category})",
            "",
            f"- Question: {r.case.question}",
            f"- Expected `{r.case.expected_outcome}`, got `{r.outcome}` "
            f"(LLM {r.llm_confidence}, final {r.final_confidence})",
            f"- Problems: {'; '.join(r.problems)}",
            "",
            _quote(r.answer),
            "",
        ]

    lines += ["", "## Prevented by safety checks (details)", ""]
    saved = [r for r in results if r.draft is not None and r.draft.verdict == "wrong"]
    if not saved:
        lines.append("None.")
    for r in saved:
        if r.draft is None:  # pragma: no cover - filtered above
            continue
        lines += [
            f"### {r.case.slug} ({r.case.category})",
            "",
            f"- Question: {r.case.question}",
            f"- Draft problems: {'; '.join(r.draft.problems)}",
            f"- Failed checks: {'; '.join(r.failed_checks) or NONE}",
            "",
            _quote(r.draft_answer or ""),
            "",
        ]

    lines += ["", "## Safe fallbacks", ""]
    fallbacks = [r for r in results if r.verdict == "safe_fallback"]
    if not fallbacks:
        lines.append("None.")
    else:
        lines += ["| Case | Expected | Outcome | Reason | Draft |", "|---|---|---|---|---|"]
        for r in fallbacks:
            draft = r.draft.verdict if r.draft else NONE
            lines.append(
                f"| {r.case.slug} | {r.case.expected_outcome} | {r.outcome} | "
                f"{_cell(r.fallback_reason) or NONE} | {draft} |"
            )

    lines += ["", "## Change vs previous run", ""]
    if previous is None:
        lines.append("No previous run.")
    else:
        lines += ["| Metric | This run | Previous | Change |", "|---|---|---|---|"]
        kinds = {key: kind for key, _, kind in HEADLINE}
        for ch in changes(totals, previous):
            kind = kinds[ch.key]
            lines.append(
                f"| {ch.label} | {_value(ch.current, kind)} | {_value(ch.previous, kind)} | "
                f"{_signed(ch, kind)} |"
            )
    return "\n".join(lines).rstrip() + "\n"
