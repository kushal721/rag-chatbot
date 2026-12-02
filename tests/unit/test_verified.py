"""Verified answers: placeholders, selection with the entity guard, template validation."""

import uuid
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.business import load_business_config
from app.livedata.service import load_snapshot
from app.pipeline.verified import (
    auto_convert,
    format_value,
    placeholder_datasets,
    placeholders,
    render,
    select_verified,
    validate_template,
)
from app.repo.live_data import DatasetDef, FieldDef, LiveFact
from app.repo.verified import VerifiedAnswer, VerifiedMatch
from tests.fakes import KATHMANDU, FakeLiveDataRepo

ROOT = Path(__file__).resolve().parents[2]
ENTITIES = load_business_config(ROOT / "app" / "business.json").entities
TZ = ZoneInfo("Asia/Kathmandu")
JAN5 = datetime(2027, 1, 5, 9, 0, tzinfo=KATHMANDU)
JAN7 = datetime(2027, 1, 7, 9, 0, tzinfo=KATHMANDU)


def fact(key: str, when: datetime = JAN5, **values: str | int | float) -> LiveFact:
    return LiveFact(key, values, when, "seed")


SNAPSHOT = {
    "trek_prices": {
        "abc": fact("abc", trek_name="Annapurna Base Camp", price_usd=950, days=10),
        "ebc": fact("ebc", JAN7, trek_name="Everest Base Camp", price_usd=1450, days=14),
    },
    "departures": {
        "abc-2027-03-06": fact("abc-2027-03-06", trek="abc", date="2027-03-06", seats_left=6),
    },
    "offers": {"group4": fact("group4", discount_percent=10, valid_until="2027-06-30")},
    "permit_fees": {"acap": fact("acap", fee_npr=3000)},
}
DIRECT, CONTEXT = 0.80, 0.65
DEFINITIONS = {
    "trek_prices": DatasetDef(
        "trek_prices",
        "Trek prices",
        "key",
        (
            FieldDef("trek_name", "text"),
            FieldDef("price_usd", "money", unit="USD"),
            FieldDef("days", "int", unit="days"),
        ),
    ),
    "departures": DatasetDef(
        "departures",
        "Departures",
        "key",
        (FieldDef("trek", "text"), FieldDef("date", "date"), FieldDef("seats_left", "int")),
    ),
    "offers": DatasetDef(
        "offers",
        "Offers",
        "key",
        (FieldDef("discount_percent", "number", unit="%"), FieldDef("valid_until", "date")),
    ),
    "permit_fees": DatasetDef("permit_fees", "Permit fees", "key", (FieldDef("fee_npr", "money"),)),
}


# --- placeholders -------------------------------------------------------------------------------


def test_parse_placeholders() -> None:
    template = "ABC is {trek_prices.price_usd:abc|usd} for {trek_prices.days:abc} days."
    found = placeholders(template)
    assert [(p.dataset, p.field, p.key, p.fmt) for p in found] == [
        ("trek_prices", "price_usd", "abc", "usd"),
        ("trek_prices", "days", "abc", None),
    ]
    assert template[found[0].start : found[0].end] == "{trek_prices.price_usd:abc|usd}"
    assert found[0].fact_id == "trek_prices:abc:price_usd"
    assert placeholders("No {placeholders} here {Bad.Case:x}") == []
    assert placeholder_datasets([template, "{offers.discount_percent:group4|percent}"]) == {
        "trek_prices",
        "offers",
    }


@pytest.mark.parametrize(
    ("value", "fmt", "expected"),
    [
        (1450, "usd", "USD 1,450"),
        (950.5, "usd", "USD 950.50"),
        (3000, "npr", "NPR 3,000"),
        (10, "percent", "10%"),
        (12.5, "percent", "12.5%"),
        (1450, "number", "1,450"),
        ("2027-03-06", "date", "6 March 2027"),
        (10, None, "10"),
        ("Annapurna Base Camp", None, "Annapurna Base Camp"),
        ("abc", "usd", None),
        (10, "date", None),
        ("not a date", "date", None),
        (True, "number", None),
    ],
)
def test_format_value(value: str | int | float, fmt: str | None, expected: str | None) -> None:
    assert format_value(value, fmt) == expected


def test_render_with_as_of() -> None:
    rendered = render(
        "ABC costs {trek_prices.price_usd:abc|usd} and EBC {trek_prices.price_usd:ebc|usd}.",
        SNAPSHOT,
        TZ,
    )
    assert rendered.ok
    # The oldest update date is the honest one.
    assert rendered.text == "ABC costs USD 950 and EBC USD 1,450 (as of 5 January 2027)."
    assert rendered.as_of == date(2027, 1, 5)
    assert [f.value for f in rendered.filled] == [950, 1450]


def test_render_without_live_values_or_final_punctuation() -> None:
    assert render("Insurance is required.", SNAPSHOT, TZ).text == "Insurance is required."
    plain = render("Group discount: {offers.discount_percent:group4|percent}", SNAPSHOT, TZ)
    assert plain.text == "Group discount: 10% (as of 5 January 2027)"


@pytest.mark.parametrize(
    "placeholder",
    [
        "{nope.price_usd:abc}",  # unknown data set
        "{trek_prices.price_usd:mustang}",  # unknown key
        "{trek_prices.altitude:abc}",  # unknown field
        "{permit_fees.fee_usd:acap}",  # blank optional value
        "{trek_prices.price_usd:abc|euro}",  # unknown format
        "{trek_prices.trek_name:abc|usd}",  # format doesn't fit
    ],
)
def test_unresolved(placeholder: str) -> None:
    rendered = render(f"It is {placeholder}.", SNAPSHOT, TZ)
    assert not rendered.ok
    assert [p.text for p in rendered.unresolved] == [placeholder]
    assert placeholder in rendered.text
    assert "as of" not in rendered.text


async def test_load_snapshot_skips_unknown_datasets() -> None:
    repo = FakeLiveDataRepo()
    await repo.create_dataset(
        DatasetDef("trek_prices", "Trek prices", "key", (FieldDef("price_usd", "money"),))
    )
    await repo.upsert_fact("trek_prices", "abc", {"price_usd": 950}, "seed")
    snapshot = await load_snapshot(repo, ["trek_prices", "nope", "trek_prices"])
    assert list(snapshot) == ["trek_prices"]
    assert snapshot["trek_prices"]["abc"].values == {"price_usd": 950}


# --- selection ----------------------------------------------------------------------------------


def match(question: str, template: str, similarity: float, **kw: object) -> VerifiedMatch:
    answer = VerifiedAnswer(
        id=uuid.uuid4(),
        question=question,
        answer_template=template,
        version=1,
        status="active",
        supersedes_id=None,
        group_id=None,
        related_document_ids=(),
        review_by=None,
        needs_recheck=False,
        recheck_reason=None,
        approved_by=None,
        approved_at=JAN5,
    )
    return VerifiedMatch(answer, similarity)


ABC_PRICE = "The Annapurna Base Camp trek costs {trek_prices.price_usd:abc|usd}."
INSURANCE = "Yes. Insurance covering helicopter evacuation up to 5,000 m is required."


def select(question: str, *matches: VerifiedMatch):  # type: ignore[no-untyped-def]
    return select_verified(
        question,
        matches,
        SNAPSHOT,
        entities=ENTITIES,
        direct_threshold=DIRECT,
        context_threshold=CONTEXT,
        tz=TZ,
    )


def test_direct_match() -> None:
    m = match("How much is the ABC trek?", ABC_PRICE, 0.93)
    selection = select("How much does Annapurna Base Camp cost?", m)
    assert selection.direct is not None
    assert selection.direct.match is m
    assert selection.direct.rendered.text == (
        "The Annapurna Base Camp trek costs USD 950 (as of 5 January 2027)."
    )
    assert (selection.context, selection.live, selection.recheck) == ([], [], [])


def test_direct_threshold_boundary() -> None:
    q = "How much is the ABC trek?"
    assert select(q, match(q, ABC_PRICE, 0.80)).direct is not None
    below = select(q, match(q, ABC_PRICE, 0.799))
    assert below.direct is None
    assert [v.id for v in below.context] == ["V1"]


def test_conflicting_entity_never_used() -> None:
    # The ABC answer at 0.97 must not answer an EBC question.
    selection = select(
        "How much is the EBC trek?", match("How much is the ABC trek?", ABC_PRICE, 0.97)
    )
    assert selection.direct is None
    assert selection.context == []


def test_subset_is_context_not_direct() -> None:
    generic = match("Do I need travel insurance?", INSURANCE, 0.91)
    selection = select("Do I need insurance for ABC?", generic)
    assert selection.direct is None
    assert [(v.id, v.question, v.answer) for v in selection.context] == [
        ("V1", "Do I need travel insurance?", INSURANCE)
    ]
    assert selection.context_matches == [generic]


def test_context_fills_placeholders_as_live_sources() -> None:
    template = (
        "ABC is {trek_prices.price_usd:abc|usd} for {trek_prices.days:abc} days; "
        "again {trek_prices.price_usd:abc|usd}."
    )
    selection = select(
        "Is ABC good value?",
        match("How much is the ABC trek?", template, 0.72),
        match(
            "What does the ABC trek include?",
            "Groups get {offers.discount_percent:group4|percent}.",
            0.70,
        ),
    )
    assert selection.direct is None
    assert [v.id for v in selection.context] == ["V1", "V2"]
    assert selection.context[0].answer == (
        "ABC is USD 950 for 10 days; again USD 950 (as of 5 January 2027)."
    )
    assert "{" not in selection.context[0].answer
    assert [(s.id, s.filled_in, s.dataset, s.key, dict(s.values)) for s in selection.live] == [
        ("L1", "V1", "trek_prices", "abc", {"price_usd": 950}),
        ("L2", "V1", "trek_prices", "abc", {"days": 10}),
        ("L3", "V2", "offers", "group4", {"discount_percent": 10}),
    ]


def test_unresolved_direct_flagged_and_not_used() -> None:
    broken = match("How much is the ABC trek?", "It costs {trek_prices.price_eur:abc}.", 0.95)
    selection = select("How much is the ABC trek?", broken)
    assert selection.direct is None
    assert selection.context == []
    assert selection.recheck == [broken.answer.id]


def test_unresolved_context_flagged_and_left_out() -> None:
    broken = match("ABC permit?", "Fee {permit_fees.fee_usd:acap|usd}.", 0.70)
    fine = match("Do I need travel insurance?", INSURANCE, 0.68)
    selection = select("What do I need for ABC?", broken, fine)
    assert [v.question for v in selection.context] == ["Do I need travel insurance?"]
    assert selection.recheck == [broken.answer.id]


def test_only_first_direct_candidate_is_tried() -> None:
    q = "How much is the ABC trek?"
    broken = match(q, "It costs {trek_prices.price_eur:abc}.", 0.96)
    second = match("ABC trek price?", ABC_PRICE, 0.90)
    selection = select(q, second, broken)  # order given doesn't matter
    assert selection.direct is None
    assert selection.recheck == [broken.answer.id]
    assert [v.question for v in selection.context] == ["ABC trek price?"]


def test_context_threshold_and_limit() -> None:
    q = "Tell me about trekking"
    many = [match(f"Generic question {i}?", "Yes.", 0.79 - i * 0.01) for i in range(5)]
    low = match("Unrelated?", "No.", 0.64)
    selection = select(q, low, *many)
    assert [v.question for v in selection.context] == [
        "Generic question 0?",
        "Generic question 1?",
        "Generic question 2?",
    ]


# --- validate_template --------------------------------------------------------------------------


def issues(
    template: str, question: str = "How much is the ABC trek?", draft: list[str] | None = None
):  # type: ignore[no-untyped-def]
    return validate_template(template, question, SNAPSHOT, draft or [], ENTITIES, DEFINITIONS)


def test_valid_templates() -> None:
    assert issues(ABC_PRICE) == []
    assert issues(INSURANCE) == []  # altitude allowed
    assert issues("The trek is 115 km and needs minimum 2 trekkers.") == []
    assert issues("Departures: {departures.date:abc-2027-03-06|date}.") == []


@pytest.mark.parametrize(
    ("template", "kind", "text", "suggestion"),
    [
        ("ABC costs USD 950.", "money", "USD 950", "{trek_prices.price_usd:abc|usd}"),
        ("ABC costs $950.", "money", "$950", "{trek_prices.price_usd:abc|usd}"),
        ("The permit is Rs 3,000.", "money", "Rs 3,000", "{permit_fees.fee_npr:acap|npr}"),
        ("Groups get 10% off.", "percent", "10%", "{offers.discount_percent:group4|percent}"),
        (
            "Next departure 6 March 2027.",
            "date",
            "6 March 2027",
            "{departures.date:abc-2027-03-06|date}",
        ),
        (
            "Only 6 seats left.",
            "seats",
            "6 seats",
            "{departures.seats_left:abc-2027-03-06} seats",
        ),
        ("It takes 10 days.", "live_value", "10", "{trek_prices.days:abc}"),
    ],
)
def test_rejected_literals(template: str, kind: str, text: str, suggestion: str) -> None:
    [issue] = issues(template)
    assert (issue.kind, issue.text, issue.suggestion) == (kind, text, suggestion)
    assert template[issue.start : issue.end] == text


def test_literal_without_matching_live_value_has_no_suggestion() -> None:
    [issue] = issues("It costs USD 999.")
    assert (issue.kind, issue.suggestion) == ("money", None)


def test_live_value_only_for_relevant_rows() -> None:
    # 14 is EBC's length; the question is about ABC and the draft didn't use EBC.
    assert issues("It takes 14 days.") == []
    assert [i.kind for i in issues("It takes 14 days.", "How long is EBC?")] == ["live_value"]
    draft = ["trek_prices:ebc:days"]
    assert [i.kind for i in issues("It takes 14 days.", "How long?", draft)] == ["live_value"]


def test_unknown_placeholder_rejected() -> None:
    [issue] = issues("It costs {trek_prices.price_eur:abc|usd}.")
    assert issue.kind == "placeholder"
    assert "no value for 'price_eur'" in issue.message
    [bad_format] = issues("It costs {trek_prices.price_usd:abc|euro}.")
    assert "unknown format 'euro'" in bad_format.message
    [bad_set] = issues("{weather.temp:abc}")
    assert "unknown data set 'weather'" in bad_set.message


def test_numbers_inside_placeholders_ignored() -> None:
    assert issues("Departure {departures.date:abc-2027-03-06|date} has seats.") == []


def test_ambiguous_suggestion_left_empty() -> None:
    snapshot = {
        "trek_prices": {"abc": fact("abc", price_usd=950), "xyz": fact("xyz", price_usd=950)}
    }
    [issue] = validate_template("Costs USD 950.", "Price?", snapshot, [], ENTITIES)
    assert issue.suggestion is None


# --- auto_convert -------------------------------------------------------------------------------


def test_auto_convert_exact_draft_values() -> None:
    draft = ["trek_prices:abc:price_usd", "trek_prices:abc:days"]
    result = auto_convert("ABC is USD 950 for 10 days at 4,130 m.", SNAPSHOT, draft)
    assert result.template == (
        "ABC is {trek_prices.price_usd:abc|usd} for {trek_prices.days:abc} days at 4,130 m."
    )
    assert result.replaced == [
        ("USD 950", "{trek_prices.price_usd:abc|usd}"),
        ("10", "{trek_prices.days:abc}"),
    ]
    assert issues(result.template, draft=draft) == []
    assert render(result.template, SNAPSHOT, TZ).text.startswith("ABC is USD 950 for 10 days")


def test_auto_convert_leaves_values_not_in_draft() -> None:
    result = auto_convert(
        "EBC is USD 1,450; groups get 10% off.", SNAPSHOT, ["trek_prices:abc:price_usd"]
    )
    assert result.replaced == []
    assert [i.kind for i in issues(result.template)] == ["money", "percent"]


def test_auto_convert_seats_and_dates() -> None:
    draft = ["departures:abc-2027-03-06:date", "departures:abc-2027-03-06:seats_left"]
    result = auto_convert("On 6 March 2027 there are 6 seats.", SNAPSHOT, draft)
    assert result.template == (
        "On {departures.date:abc-2027-03-06|date} there are "
        "{departures.seats_left:abc-2027-03-06} seats."
    )


def test_suggestion_respects_field_kind() -> None:
    # 10 is both ABC's length in days and the group discount; "10%" is the discount.
    [typed] = issues("Groups get 10% off.")
    assert typed.suggestion == "{offers.discount_percent:group4|percent}"
    # A bare 10 is ABC's length, never the percentage.
    [bare] = issues("ABC takes 10 days.", draft=["offers:group4:discount_percent"])
    assert bare.suggestion == "{trek_prices.days:abc}"


def test_auto_convert_respects_field_kind() -> None:
    draft = ["trek_prices:abc:days", "offers:group4:discount_percent"]
    result = auto_convert("10 days, and 10% off for groups.", SNAPSHOT, draft, DEFINITIONS)
    assert result.template == (
        "{trek_prices.days:abc} days, and {offers.discount_percent:group4|percent} off for groups."
    )
