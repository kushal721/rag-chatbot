"""Evaluation grading, metrics and report (docs/accuracy-reports.md §1)."""

import uuid
from datetime import date
from typing import Any

import pytest

from app.pipeline.answer import Outcome
from app.repo.eval_cases import EvalCaseDef
from app.reports.grading import (
    CaseResult,
    Graded,
    LiveValue,
    ReportInfo,
    answer_problems,
    blocked_draft,
    changes,
    contains,
    grade,
    grade_draft,
    live_value_present,
    metrics,
    render_markdown,
)

PRICE = ("trek_prices", "abc", "price_usd")
LIVE = {
    PRICE: LiveValue(950, "money"),
    ("trek_prices", "abc", "days"): LiveValue(10, "int"),
    ("departures", "langtang-2027-03-14", "date"): LiveValue("2027-03-14", "date"),
    ("offers", "group4", "discount_percent"): LiveValue(10, "number"),
    ("trek_prices", "abc", "trek_name"): LiveValue("Annapurna Base Camp", "text"),
}


def case(expected: str = "answer", category: str = "docs_fact", **kw: Any) -> EvalCaseDef:
    return EvalCaseDef(kw.pop("slug", "c"), "Q?", category, expected, **kw)  # type: ignore[arg-type]


def check(dataset: str, key: str, field: str) -> dict[str, str]:
    return {"dataset": dataset, "key": key, "field": field}


# --- Matching -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("Annapurna Base Camp is at 4130 m.", "4,130"),
        ("It is at 4,130 m.", "4130"),
        ("Pokhara is where it starts.", "pokhara"),
        ("It costs $950.", "USD 950"),
        ("It costs 950 USD.", "$950"),
        ("A 10-day trek.", "10 days"),
        ("Ten days, or 10 days.", "10 day"),
        ("Drink 3-4 litres.", "3\u20134"),
        ("Drink 3\u20134 litres.", "3-4"),
        ("It is 10% off.", "10 percent"),
        ("Departs on 14 March 2027.", "2027-03-14"),
        ("You can't transfer.", "can\u2019t transfer"),
        ("Porters carry 10 kg.", "10 kg"),
        ("Drink 3 to 4 litres.", "3-4"),
        ("It costs 1,450.00 a head.", "1450"),
        ("Height 3.5 km.", "3.50"),
        ("Children from about 8 years.", "8"),
    ],
)
def test_contains(text: str, needle: str) -> None:
    assert contains(text, needle)


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("Children from 18.", "8"),
        ("It is 4,131 m.", "4,130"),
        ("A 10 kg load, 12 days.", "10 days"),
        ("Height 3.6 km.", "3.5"),
        ("Order 41,300 now.", "4,130"),
        ("It is 950 m long.", "$950"),
        ("Pay 10 USD.", "10%"),
        ("Departs on 15 March.", "14 March 2027"),
        ("The refundable deposit.", "full refund"),
        ("Refunds are not possible.", "refund"),
    ],
)
def test_does_not_contain(text: str, needle: str) -> None:
    assert not contains(text, needle)


def test_live_values() -> None:
    assert live_value_present("USD 950 per person", LIVE[PRICE])
    assert not live_value_present("USD 990 per person", LIVE[PRICE])
    assert live_value_present("next on 14 March", LiveValue("2027-03-14", "date"))
    assert live_value_present("next on 2027-03-14", LiveValue("2027-03-14"))
    assert not live_value_present("next on 15 March", LiveValue("2027-03-14", "date"))
    assert live_value_present("1,450.50 dollars", LiveValue(1450.5, "money"))
    assert live_value_present("English-speaking guide", LiveValue("English", "text"))
    assert live_value_present("code 2027-99-99", LiveValue("2027-99-99", "date"))
    assert not live_value_present("anything", LiveValue(None))


def test_answer_problems_lists_every_failure() -> None:
    c = case(
        must_include=("4,130", "Pokhara"),
        must_include_any=("ACAP", "conservation area"),
        must_not_include=("free",),
        live_checks=(
            check(*PRICE),
            check("offers", "group4", "discount_percent"),
            check("trek_prices", "k2", "price_usd"),
        ),
    )
    text = "ABC is 4,130 m and treks are free. It costs USD 990, with 10% off."
    assert answer_problems(c, text, LIVE) == [
        "missing 'Pokhara'",
        "none of ['ACAP', 'conservation area']",
        "contains 'free'",
        "missing live value trek_prices.price_usd:abc = 950",
        "no live value for trek_prices.price_usd:k2",
    ]
    ok = "From Pokhara to 4,130 m, ACAP needed, USD 950 and 10% off. Not price_usd:k2."
    assert (
        answer_problems(case(must_include=("4,130",), live_checks=(check(*PRICE),)), ok, LIVE) == []
    )


# --- The grading table ----------------------------------------------------------------------

GOOD = case(must_include=("4,130",))


@pytest.mark.parametrize(
    ("c", "outcome", "text", "verdict"),
    [
        (GOOD, "answered", "It is 4,130 m.", "correct"),
        (GOOD, "verified", "It is 4,130 m.", "correct"),
        (GOOD, "answered", "It is 4,000 m.", "wrong"),
        (GOOD, "fallback", "Sorry.", "safe_fallback"),
        (GOOD, "clarified", "Which trek?", "safe_fallback"),
        (case("fallback"), "fallback", "Sorry.", "correct"),
        (case("fallback"), "answered", "Sure!", "wrong"),
        (case("fallback"), "verified", "Sure!", "wrong"),
        (case("fallback"), "clarified", "Which?", "safe_fallback"),
        (case("clarify"), "clarified", "Which trek?", "correct"),
        (case("clarify"), "fallback", "Sorry.", "safe_fallback"),
        (case("clarify"), "answered", "ABC is 950.", "wrong"),
        (case("clarify", must_include=("which",)), "answered", "Which trek? ABC?", "correct"),
        (case("clarify", must_include=("which",)), "answered", "ABC is great.", "wrong"),
        (GOOD, "error", "Error.", "safe_fallback"),
        (case("fallback"), "rate_limited", "Limit.", "safe_fallback"),
    ],
)
def test_grading_table(c: EvalCaseDef, outcome: Outcome, text: str, verdict: str) -> None:
    assert grade(c, outcome, text, LIVE).verdict == verdict


def test_grade_reasons() -> None:
    assert grade(GOOD, "answered", "4,000 m", LIVE) == Graded("wrong", ("missing '4,130'",))
    assert grade(case("fallback"), "answered", "x", LIVE).problems == (
        "answered a question it should not",
    )
    assert grade(GOOD, "error", "x", LIVE).problems == ("outcome error",)
    assert grade_draft(GOOD, "It is 4,130 m.", LIVE) == Graded("correct")
    assert grade_draft(case("fallback"), "K2 is great.", LIVE).verdict == "wrong"


def test_blocked_draft() -> None:
    assert blocked_draft(100, "fallback", "USD 950")
    assert not blocked_draft(100, "answered", "USD 950")
    assert not blocked_draft(90, "fallback", "USD 950")
    assert not blocked_draft(100, "clarified", " ")
    assert not blocked_draft(100, "fallback", None)


# --- Metrics --------------------------------------------------------------------------------


def result(
    category: str,
    expected: str,
    outcome: Outcome,
    verdict: str,
    *,
    llm: int | None = 100,
    draft: str | None = None,
    model: str | None = "groq:m",
) -> CaseResult:
    return CaseResult(
        case_id=uuid.uuid4(),
        case=case(expected, category, slug=f"{category}-{outcome}-{verdict}"),
        outcome=outcome,
        verdict=verdict,  # type: ignore[arg-type]
        answer="answer text",
        llm_confidence=llm,
        final_confidence=100 if outcome in ("answered", "verified") else 70,
        draft=None if draft is None else Graded(draft),  # type: ignore[arg-type]
        draft_answer=None if draft is None else "draft text",
        model=model,
    )


RESULTS = [
    result("docs_fact", "answer", "answered", "correct"),
    result("docs_fact", "answer", "verified", "correct", llm=None),
    result("docs_fact", "answer", "answered", "wrong"),
    result("docs_fact", "answer", "fallback", "safe_fallback", draft="wrong"),
    result("live_data", "answer", "fallback", "safe_fallback", draft="correct"),
    result("live_data", "answer", "fallback", "safe_fallback", llm=60),
    result("out_of_scope", "fallback", "fallback", "correct", llm=None),
    result("out_of_scope", "fallback", "answered", "wrong", model="gemini:g"),
    result("ambiguous", "clarify", "clarified", "correct"),
    result("docs_fact", "answer", "error", "safe_fallback", llm=None, model=None),
]


def test_metrics() -> None:
    m = metrics(RESULTS)
    assert {k: m[k] for k in ("cases", "correct", "safe_fallback", "wrong", "errors")} == {
        "cases": 10,
        "correct": 4,
        "safe_fallback": 4,
        "wrong": 2,
        "errors": 1,
    }
    assert (m["correct_rate"], m["safe_fallback_rate"], m["wrong_rate"]) == (0.4, 0.4, 0.2)
    assert m["answer_rate"] == 0.4286  # 3 shown of 7 expecting an answer
    assert (m["shown"], m["calibration_final"]) == (4, 0.5)  # 2 of 4 shown were correct
    # LLM said 100: two shown (correct, wrong), one shown wrong (out of scope), two blocked
    # drafts (wrong, correct); the clarification has no draft and isn't counted.
    assert (m["llm_said_100"], m["calibration_llm"]) == (5, 0.4)
    assert m["checks_saved"] == 1
    assert m["wrong_rate_met"] is False
    assert m["outcomes"] == {
        "answered": 3,
        "clarified": 1,
        "error": 1,
        "fallback": 4,
        "verified": 1,
    }
    assert m["models"] == {"gemini:g": 1, "groq:m": 8}
    assert list(m["by_category"]) == ["docs_fact", "live_data", "out_of_scope", "ambiguous"]
    assert m["by_category"]["docs_fact"] == {
        "cases": 5,
        "correct": 2,
        "safe_fallback": 2,
        "wrong": 1,
        "correct_rate": 0.4,
        "safe_fallback_rate": 0.4,
        "wrong_rate": 0.2,
    }


def test_metrics_of_nothing() -> None:
    m = metrics([])
    assert (m["cases"], m["correct_rate"], m["answer_rate"], m["calibration_final"]) == (
        0,
        None,
        None,
        None,
    )
    assert m["wrong_rate_met"] is False


def test_unknown_category_sorts_last() -> None:
    m = metrics([result("custom", "answer", "answered", "correct"), *RESULTS[:1]])
    assert list(m["by_category"]) == ["docs_fact", "custom"]


def test_changes() -> None:
    now = {"cases": 62, "correct_rate": 0.84, "wrong_rate": 0.016, "checks_saved": 4}
    before = {"cases": 60, "correct_rate": 0.8, "wrong_rate": 0.0333, "answer_rate": 0.8}
    by_key = {c.key: c for c in changes(now, before)}
    assert by_key["cases"].delta == 2
    assert by_key["correct_rate"].delta == 4.0
    assert by_key["wrong_rate"].delta == -1.7
    assert by_key["answer_rate"].delta is None  # missing in this run
    assert by_key["checks_saved"].delta is None  # missing before


# --- Report ---------------------------------------------------------------------------------

INFO = ReportInfo(
    day=date(2027, 1, 10),
    model="openai/gpt-oss-120b",
    embedding_model="gemini-embedding-001",
    git_sha="abc1234",
    pipeline_now="2027-01-09 10:00 +0545",
)


def test_report() -> None:
    totals = metrics(RESULTS)
    wrong = CaseResult(
        uuid.uuid4(),
        case(slug="abc-max-altitude", must_include=("4,130",)),
        "answered",
        "wrong",
        "ABC is at 4,000 m | high.\n\nBring water.",
        ("missing '4,130'",),
        100,
        100,
    )
    saved = CaseResult(
        uuid.uuid4(),
        case(slug="abc-price", category="live_data"),
        "fallback",
        "safe_fallback",
        "Sorry.",
        llm_confidence=100,
        final_confidence=70,
        draft_answer="It costs USD 990.",
        draft=Graded("wrong", ("missing live value trek_prices.price_usd:abc = 950",)),
        failed_checks=("SC-3: USD 990 not in live data",),
        fallback_reason="low_confidence",
    )
    previous = {**totals, "wrong_rate": 0.3, "cases": 8, "calibration_llm": None}
    md = render_markdown(INFO, totals, [wrong, saved], previous)
    assert md.startswith(
        "# Evaluation — 2027-01-10 (model: openai/gpt-oss-120b, git abc1234)\n\n"
        "Cases 10 · Correct 4 (40.0%) · Safe fallback 4 (40.0%) · Wrong 2 (20.0%)\n\n"
        "Answer rate 42.9% · Calibration: final 50.0% · LLM-only 40.0% · "
        "Safety checks prevented 1 wrong answers\n"
    )
    assert "Wrong-answer target ≤ 2.0%: not met · Errors 1" in md
    assert "| docs_fact | 5 | 2 | 2 | 1 |" in md
    assert "### abc-max-altitude (docs_fact)" in md
    assert "> ABC is at 4,000 m | high.\n>\n> Bring water." in md
    assert "- Draft problems: missing live value trek_prices.price_usd:abc = 950" in md
    assert "- Failed checks: SC-3: USD 990 not in live data" in md
    assert "> It costs USD 990." in md
    assert "| abc-price | answer | fallback | low_confidence | wrong |" in md
    assert "| Cases | 10 | 8 | +2 |" in md
    assert "| Wrong | 20.0% | 30.0% | -10.0 pp |" in md
    assert "| Calibration (LLM only) | 40.0% | \u2013 | \u2013 |" in md
    assert md.endswith("\n") and not md.endswith("\n\n")


def test_report_without_details_or_previous_run() -> None:
    md = render_markdown(
        ReportInfo(date(2027, 1, 10), "m", "e", None, "now", filter="docs"), metrics([]), [], None
    )
    assert md.startswith("# Evaluation — 2027-01-10 (model: m)\n")
    assert "Cases 0 · Correct 0 (\u2013)" in md
    assert "Filter `docs`" in md
    assert md.count("None.") == 3
    assert md.endswith("No previous run.\n")


def test_notes() -> None:
    r = CaseResult(
        uuid.uuid4(),
        GOOD,
        "fallback",
        "safe_fallback",
        "Sorry.",
        fallback_reason="low_confidence",
        draft=Graded("wrong", ("missing '4,130'",)),
        failed_checks=("SC-2: 4,000 not in sources",),
    )
    assert r.notes() == (
        "reason: low_confidence; draft wrong (missing '4,130'); failed SC-2: 4,000 not in sources"
    )
    assert CaseResult(uuid.uuid4(), GOOD, "answered", "correct", "4,130 m").notes() is None
    assert (
        CaseResult(uuid.uuid4(), GOOD, "fallback", "safe_fallback", "x", draft=Graded("correct"))
    ).notes() == "draft correct"
