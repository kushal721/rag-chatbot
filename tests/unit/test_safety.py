"""Safety checks SC-1..SC-3 and the shared normaliser (app/pipeline/safety.py)."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.business import load_business_config
from app.livedata.tools import LiveSource
from app.pipeline.generate import Context, VerifiedContext
from app.pipeline.retrieval import DocumentSource
from app.pipeline.safety import (
    CAP_SC1,
    CAP_SC2,
    CAP_SC3,
    CheckResult,
    DateValue,
    LiveValues,
    SafetyResult,
    collect_sources,
    dates,
    final_confidence,
    is_live_question,
    money_amounts,
    numbers,
    percentages,
    quoted_terms,
    run_checks,
    sc1_citation,
    sc2_grounding,
    sc3_live_data,
    seat_counts,
)
from app.repo.retrieval import ChunkHit
from tests.fakes import KATHMANDU

ROOT = Path(__file__).resolve().parents[2]
TRIGGERS = load_business_config(ROOT / "app" / "business.json").live_field_triggers
TZ = ZoneInfo("Asia/Kathmandu")
UPDATED = datetime(2027, 1, 5, 9, 0, tzinfo=KATHMANDU)


def D(*values: str) -> list[Decimal]:
    return [Decimal(v) for v in values]


def live(id: str, values: dict[str, str | int | float], key: str = "abc") -> LiveSource:
    return LiveSource(id, "trek_prices", "Trek prices", key, values, UPDATED)


ABC_PRICE = live("L1", {"trek_name": "Annapurna Base Camp", "price_usd": 950, "days": 10})
DEPARTURE = LiveSource(
    "L2",
    "departures",
    "Departures",
    "abc-2027-03-06",
    {"trek": "abc", "date": "2027-03-06", "seats_left": 6},
    UPDATED,
)
OFFER_VALUES: dict[str, str | int | float] = {"discount_percent": 10, "valid_until": "2027-06-30"}
OFFER = LiveSource("L3", "offers", "Offers", "group4", OFFER_VALUES, UPDATED)
LIVE = LiveValues.of([ABC_PRICE, DEPARTURE, OFFER], [UPDATED.date()])
DOC = "Day 6: Trek from Deurali (3,200 m) to ABC (4,130 m). The trek takes 10 days."


# --- extraction -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ABC is at 4,130 m", D("4130")),
        ("ABC is at 4130m", D("4130")),
        ("a 10-day trek", D("10")),
        ("costs $1,450.00", D("1450")),
        ("between 3,000 and 4,000 m", D("3000", "4000")),
        ("as cited in D3 and [L1]", []),
        ("on 6 March 2027 at 9:30", D("9", "30")),
        ("no numbers here", []),
        ("version A1 of the map", []),
    ],
)
def test_numbers(text: str, expected: list[Decimal]) -> None:
    assert numbers(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("USD 950", D("950")),
        ("$950", D("950")),
        ("US$950", D("950")),
        ("950 USD", D("950")),
        ("950 dollars", D("950")),
        ("Rs 3,000", D("3000")),
        ("Rs. 3,000", D("3000")),
        ("NPR 3000", D("3000")),
        ("3,000 rupees", D("3000")),
        ("€12.50", D("12.5")),
        ("open 9 hours 30 minutes", []),
        ("4,130 m", []),
    ],
)
def test_money_amounts(text: str, expected: list[Decimal]) -> None:
    assert money_amounts(text) == expected


def test_percentages_and_seats() -> None:
    assert percentages("10% off, or 5 percent, or 2.5 per cent") == D("10", "5", "2.5")
    assert seat_counts("6 seats left, 1 seat, 2 open spots, 3 spaces") == D("6", "1", "2", "3")
    assert seat_counts("5 places to visit; 10 days") == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2027-03-06", [DateValue(3, 6, 2027)]),
        ("06/03/2027", [DateValue(3, 6, 2027)]),
        ("6 March 2027", [DateValue(3, 6, 2027)]),
        ("6th of March", [DateValue(3, 6)]),
        ("March 6, 2027", [DateValue(3, 6, 2027)]),
        ("Mar 6", [DateValue(3, 6)]),
        ("Sept 30th", [DateValue(9, 30)]),
        ("on 1 May", [DateValue(5, 1)]),
        ("you may 5 times", []),
        ("31 February 2027", []),
        ("March 2027", []),
        ("from 6 March to 20 March 2027", [DateValue(3, 6), DateValue(3, 20, 2027)]),
    ],
)
def test_dates(text: str, expected: list[DateValue]) -> None:
    assert dates(text) == expected


def test_date_matching() -> None:
    assert DateValue(3, 6).matches(DateValue(3, 6, 2027))
    assert DateValue(3, 6, 2027).matches(DateValue(3, 6, 2027))
    assert not DateValue(3, 6, 2028).matches(DateValue(3, 6, 2027))
    assert not DateValue(3, 7).matches(DateValue(3, 6))
    assert str(DateValue(3, 6)) == "????-03-06"


def test_quoted_terms() -> None:
    assert quoted_terms('Ask for the "Sanctuary package" or “Tea house”.') == [
        "Sanctuary package",
        "Tea house",
    ]


# --- SC-3 live-question triggers ----------------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "How much is the ABC trek?",
        "Any seats left on 6 March?",
        "kati ho?",
        "What's the PRICE of EBC?",
        "Is the permit fee paid in rupees?",
        "Can I pay in $?",
        "Do you have discounts for groups?",
        "When is the next departure?",
        "How much deposit do I pay?",
        "What is the deposit percentage?",
    ],
)
def test_live_question_triggers(question: str) -> None:
    assert is_live_question(question, TRIGGERS)


@pytest.mark.parametrize(
    "question",
    [
        "Is wifi available on the trek?",
        "Do you offer vegetarian food?",
        "How much water should I carry?",
        "What are the best dates to trek?",
        "What are your office hours?",
        "Is it an ideal trek for beginners?",
        "Do I need a pricey sleeping bag?",
        "Do I get the deposit back if I cancel 60 days before?",
        "How do I pay the deposit?",
    ],
)
def test_live_question_false_positives(question: str) -> None:
    assert not is_live_question(question, TRIGGERS)


# --- SC-1 ---------------------------------------------------------------------------------------


def test_sc1() -> None:
    assert sc1_citation(100, ["D1"], ["D1", "L1"]).passed
    no_citations = sc1_citation(100, [], ["D1"])
    assert (no_citations.passed, no_citations.cap) == (False, CAP_SC1)
    assert "no sources cited" in no_citations.detail
    unknown = sc1_citation(100, ["D1", "D9"], ["D1"])
    assert not unknown.passed and "D9" in unknown.detail
    below = sc1_citation(95, [], [])
    assert below.passed and below.cap is None


# --- SC-2 ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        "ABC is at 4,130 m.",
        "ABC is at 4130m and Deurali at 3200 m.",
        "It is a 10-day trek.",
        'Day 6 goes from "Deurali" to ABC.',
        "Yes.",
    ],
)
def test_sc2_grounded(answer: str) -> None:
    assert sc2_grounding(answer, [DOC]).passed


def test_sc2_money_and_date_normalised() -> None:
    sources = ["price_usd = 950; updated 2027-01-05", "departure 2027-03-06"]
    assert sc2_grounding("It costs $950 (as of 5 January 2027).", sources).passed
    assert sc2_grounding("USD 950 for the 6 March 2027 departure.", sources).passed
    assert sc2_grounding("950 USD, departing March 6.", sources).passed
    assert sc2_grounding("Prices are for 2027.", sources).passed


def test_sc2_failures() -> None:
    missing = sc2_grounding("ABC is at 4,200 m and takes 12 days.", [DOC])
    assert (missing.passed, missing.cap) == (False, CAP_SC2)
    assert "numbers not in sources: 4200, 12" in missing.detail
    date = sc2_grounding("Next departure is 9 March.", ["departure 2027-03-06"])
    assert not date.passed and "dates not in sources: ????-03-09" in date.detail
    quoted = sc2_grounding('Ask for the "Sanctuary package".', [DOC])
    assert not quoted.passed and "Sanctuary package" in quoted.detail


def test_sc2_no_sources_fails_any_number() -> None:
    assert not sc2_grounding("It takes 10 days.", []).passed
    assert sc2_grounding("I don't know.", []).passed


# --- SC-3 ---------------------------------------------------------------------------------------


def sc3(answer: str, question: str = "Tell me about ABC", *, used: bool = True) -> CheckResult:
    return sc3_live_data(answer, question, LIVE, live_used=used, triggers=TRIGGERS)


@pytest.mark.parametrize(
    "answer",
    [
        "The ABC trek costs USD 950 (as of 5 January 2027).",
        "It's $950.",
        "The 6 March departure has 6 seats left.",
        "Groups get 10% off until 30 June 2027.",
        "ABC is at 4,130 m and takes 10 days.",  # not live kinds: SC-2's business
    ],
)
def test_sc3_passes(answer: str) -> None:
    assert sc3(answer, "How much is the ABC trek?").passed


@pytest.mark.parametrize(
    ("answer", "detail"),
    [
        ("The ABC trek costs USD 990.", "amounts not from live data: 990"),
        ("The permit costs Rs 3,000.", "amounts not from live data: 3000"),
        ("Get 15% off.", "percentages not from live data: 15"),
        ("Only 2 seats left.", "seat counts not from live data: 2"),
        ("Next departure: 20 March 2027.", "dates not from live data: 2027-03-20"),
    ],
)
def test_sc3_values_not_from_live_data(answer: str, detail: str) -> None:
    result = sc3(answer)
    assert (result.passed, result.cap) == (False, CAP_SC3)
    assert detail in result.detail


def test_sc3_live_question_without_live_data() -> None:
    result = sc3("Please contact us for prices.", "How much is the ABC trek?", used=False)
    assert not result.passed
    assert "no live data was used" in result.detail
    assert sc3("Wifi is available in most teahouses.", "Is wifi available?", used=False).passed


def test_sc3_price_only_in_document_fails() -> None:
    # The LLM copied a price from document text; no live data has it.
    result = sc3_live_data(
        "It costs USD 1,200.",
        "How much is Mustang?",
        LiveValues.of([]),
        live_used=True,
        triggers=TRIGGERS,
    )
    assert not result.passed


# --- final confidence and run_checks --------------------------------------------------------------


def test_final_confidence_never_raises() -> None:
    failed = CheckResult("SC-3", False, CAP_SC3, "x")
    passed = CheckResult("SC-1", True, None, "ok")
    assert final_confidence(100, [passed]) == 100
    assert final_confidence(100, [failed, CheckResult("SC-2", False, CAP_SC2, "y")]) == 70
    assert final_confidence(40, [failed]) == 40
    assert final_confidence(85, []) == 85


def doc(id: str, text: str) -> DocumentSource:
    hit = ChunkHit(1, uuid.uuid4(), "abc", "ABC Trek", 0, None, text, None, None, 0.8)
    return DocumentSource(id, hit, 0.01)


def checks(
    answer: str,
    cited: list[str],
    *,
    confidence: int = 100,
    question: str = "How much is the ABC trek?",
    clarifying: str | None = None,
    tool_sources: list[LiveSource] | None = None,
    context: Context | None = None,
) -> SafetyResult:
    context = context or Context(documents=[doc("D1", DOC)])
    tool_sources = [ABC_PRICE] if tool_sources is None else tool_sources
    texts, live_values = collect_sources(context, tool_sources, TZ)
    return run_checks(
        question=question,
        answer=answer,
        confidence=confidence,
        cited_sources=cited,
        clarifying_question=clarifying,
        source_texts=texts,
        live=live_values,
        live_used=bool(tool_sources or context.live),
        triggers=TRIGGERS,
    )


def test_run_checks_all_pass() -> None:
    result = checks("The ABC trek costs USD 950 for 10 days (as of 5 January 2027).", ["L1"])
    assert result.final_confidence == 100
    assert [c.name for c in result.checks] == ["SC-1", "SC-2", "SC-3"]
    assert all(c.passed for c in result.checks)


def test_run_checks_llm_100_but_price_from_document() -> None:
    context = Context(documents=[doc("D1", "Old brochure: ABC costs USD 900.")])
    result = checks("ABC costs USD 900.", ["D1"], context=context)
    assert result.final_confidence == CAP_SC3
    failed = [c.name for c in result.checks if not c.passed]
    assert failed == ["SC-3"]


def test_run_checks_lowest_cap_wins() -> None:
    result = checks("ABC costs USD 990.", ["D9"])
    assert {c.name for c in result.checks if not c.passed} == {"SC-1", "SC-2", "SC-3"}
    assert result.final_confidence == CAP_SC3


def test_placeholder_values_count_as_live() -> None:
    placeholder = live("L1", {"price_usd": 950})
    context = Context(
        verified=[VerifiedContext("V1", "ABC price?", "USD 950 (as of 5 January 2027).")],
        live=[LiveSource(**{**placeholder.__dict__, "filled_in": "V1"})],
    )
    result = checks("It's USD 950.", ["V1", "L1"], context=context, tool_sources=[])
    assert result.final_confidence == 100


def test_clarification_checked_against_all_sources() -> None:
    ok = checks(
        "", [], confidence=60, question="How much is the trek?", clarifying="Which trek, ABC?"
    )
    assert ok.clarification_ok
    bad = checks(
        "", [], confidence=60, question="How much is it?", clarifying="The 12-day one or ABC?"
    )
    assert not bad.clarification_ok
    assert bad.final_confidence == 60


def test_collect_sources() -> None:
    context = Context(
        documents=[doc("D1", DOC)], verified=[VerifiedContext("V1", "Q?", "A.")], live=[]
    )
    texts, values = collect_sources(context, [DEPARTURE], TZ)
    assert set(texts) == {"D1", "V1", "L2"}
    assert texts["V1"] == "Q?\nA."
    assert texts["L2"] == (
        "departures abc-2027-03-06: trek = abc; date = 2027-03-06; seats_left = 6; "
        "updated 2027-01-05"
    )
    assert Decimal(6) in values.numbers
    assert DateValue(3, 6, 2027) in values.dates
    assert DateValue(1, 5, 2027) in values.dates


def test_live_values_from_sources() -> None:
    values = LiveValues.of([live("L1", {"price": 950.5, "flag": True, "note": "text"})])  # type: ignore[dict-item]
    assert values.numbers == frozenset({Decimal("950.5")})
    assert values.dates == ()
    assert LiveValues.of([], [date(2027, 1, 5)]).dates == (DateValue(1, 5, 2027),)
