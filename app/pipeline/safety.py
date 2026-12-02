"""Safety checks SC-1..SC-3 as pure functions; they can only lower confidence.

answer-pipeline.md step 5 and ADR-0004. Each check returns a `CheckResult`; the final
confidence is the LLM's confidence lowered to the cap of every failed check. Nothing here does
I/O, and nothing here can raise the confidence.

The extraction helpers (`money_amounts`, `dates`, `numbers`, ...) are the shared normaliser:
`validate_template` (#15) uses them to reject literal live values in verified answers.

Normalisation, by design lenient on wording and strict on values:
- Numbers compare by value: "4,130 m" = "4130m", "10 days" = "10-day", "1450.00" = "1,450".
- Money is a number next to a currency symbol or code: "$950" = "USD 950" = "950 USD".
- Dates compare by month and day, and by year when both sides give one: "6 March 2027" =
  "2027-03-06" = "March 6" = "06/03/2027" (DD/MM/YYYY).
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, tzinfo
from decimal import Decimal
from typing import Literal

from app.business import normalise
from app.livedata.tools import LiveSource
from app.pipeline.generate import Context

CAP_SC1 = 90
CAP_SC2 = 80
CAP_SC3 = 70

_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_NUMBER = re.compile(rf"(?<![A-Za-z\d.,])(?:{_NUM})(?!\d)")
_CURRENCY_BEFORE = r"(?:US\$|\$|€|£|₹|(?<![A-Za-z])(?:USD|NPR|NRs|Rs|INR|EUR|GBP)\.?)"
_CURRENCY_AFTER = r"(?:USD|NPR|INR|EUR|GBP|dollars?|rupees?)\b"
_MONEY = re.compile(
    rf"(?P<ca>{_CURRENCY_BEFORE})\s?(?P<a>{_NUM})"
    rf"|(?<![\d.,])(?P<b>{_NUM})\s?(?P<cb>{_CURRENCY_AFTER})",
    re.IGNORECASE,
)
_PERCENT = re.compile(rf"(?<![\d.,])(?P<n>{_NUM})\s?(?:%|percent\b|per cent\b)", re.IGNORECASE)
# "places" is left out on purpose: "5 places to visit" is not a seat count.
_SEATS = re.compile(
    rf"(?<![\d.,])(?P<n>{_NUM})\s+(?:\w+\s+)?(?:seats?|spots?|spaces?)\b", re.IGNORECASE
)

_MONTHS = {
    name: i
    for i, names in enumerate(
        [
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sept", "sep"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ],
        start=1,
    )
    for name in names
}
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
_ORD = r"(?:st|nd|rd|th)?"
_DATE_PATTERNS = [
    re.compile(r"(?<!\d)(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})(?!\d)"),
    re.compile(r"(?<![\d/])(?P<d>\d{1,2})/(?P<m>\d{1,2})/(?P<y>\d{4})(?!\d)"),
    re.compile(
        rf"\b(?P<d>\d{{1,2}}){_ORD}\s+(?:of\s+)?(?P<mn>{_MONTH})\b\.?(?:,?\s+(?P<y>\d{{4}})\b)?",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?P<mn>{_MONTH})\b\.?\s+(?P<d>\d{{1,2}}){_ORD}(?!\d)(?:,?\s+(?P<y>\d{{4}})\b)?",
        re.IGNORECASE,
    ),
]


@dataclass(frozen=True)
class DateValue:
    month: int
    day: int
    year: int | None = None

    def matches(self, other: "DateValue") -> bool:
        same_day = (self.month, self.day) == (other.month, other.day)
        return same_day and (self.year is None or other.year is None or self.year == other.year)

    def __str__(self) -> str:
        return f"{self.year or '????'}-{self.month:02}-{self.day:02}"


def _decimal(text: str) -> Decimal:
    return Decimal(text.replace(",", "")).normalize()


def _date_spans(text: str) -> list[tuple[int, int, DateValue]]:
    found: list[tuple[int, int, DateValue]] = []
    for pattern in _DATE_PATTERNS:
        for m in pattern.finditer(text):
            if any(start < m.end() and m.start() < end for start, end, _ in found):
                continue  # overlaps a date already found
            month_name = m.groupdict().get("mn")
            # "may" is a month only when written "May".
            if month_name and month_name.lower() == "may" and month_name[0] != "M":
                continue
            month = _MONTHS[month_name.lower()] if month_name else int(m["m"])
            year = int(m["y"]) if m["y"] else None
            try:
                date(year or 2000, month, int(m["d"]))  # 2000 is a leap year: 29 Feb is valid
            except ValueError:
                continue
            found.append((m.start(), m.end(), DateValue(month, int(m["d"]), year)))
    return sorted(found, key=lambda f: f[0])


def dates(text: str) -> list[DateValue]:
    """Calendar dates in `text`, in order."""
    return [d for _, _, d in _date_spans(text)]


def _without_dates(text: str) -> str:
    for start, end, _ in reversed(_date_spans(text)):
        text = text[:start] + " " + text[end:]
    return text


def numbers(text: str) -> list[Decimal]:
    """Every number in `text` outside dates and source IDs (D3, [L1]), by value."""
    return [value for _, _, value in number_spans(text)]


def money_amounts(text: str) -> list[Decimal]:
    """Amounts written with a currency symbol or code."""
    return [_decimal(m["a"] or m["b"]) for m in _MONEY.finditer(text)]


def percentages(text: str) -> list[Decimal]:
    return [_decimal(m["n"]) for m in _PERCENT.finditer(_without_dates(text))]


def seat_counts(text: str) -> list[Decimal]:
    """Counts of seats, spots or spaces ("2 seats", "4 open spots")."""
    return [_decimal(m["n"]) for m in _SEATS.finditer(_without_dates(text))]


LiteralKind = Literal["money", "percent", "date", "seats"]


@dataclass(frozen=True)
class LiveLiteral:
    """A value written out in text that only live data may supply (SC-3 kinds)."""

    text: str
    start: int
    end: int
    kind: LiteralKind
    value: Decimal | DateValue
    currency: str | None = None  # as written: "$", "USD", "Rs", ...
    number_start: int = 0  # where the number itself is, inside the literal
    number_end: int = 0


def live_literals(text: str) -> list[LiveLiteral]:
    """Money, percentages, dates and seat counts in `text`, with positions, in order.
    Dates are found first; the other kinds never overlap a date or each other."""
    found = [
        LiveLiteral(text[a:b], a, b, "date", d, number_start=a, number_end=b)
        for a, b, d in _date_spans(text)
    ]

    def free(start: int, end: int) -> bool:
        return not any(start < f.end and f.start < end for f in found)

    for m in _MONEY.finditer(text):
        group = "a" if m["a"] else "b"
        if free(m.start(), m.end()):
            currency = (m["ca"] or m["cb"]).rstrip(".")
            found.append(
                LiveLiteral(
                    m.group(),
                    m.start(),
                    m.end(),
                    "money",
                    _decimal(m[group]),
                    currency,
                    m.start(group),
                    m.end(group),
                )
            )
    kinds: tuple[tuple[re.Pattern[str], LiteralKind], ...] = (
        (_PERCENT, "percent"),
        (_SEATS, "seats"),
    )
    for pattern, kind in kinds:
        for m in pattern.finditer(text):
            if free(m.start(), m.end()):
                found.append(
                    LiveLiteral(
                        m.group(),
                        m.start(),
                        m.end(),
                        kind,
                        _decimal(m["n"]),
                        number_start=m.start("n"),
                        number_end=m.end("n"),
                    )
                )
    return sorted(found, key=lambda f: f.start)


def number_spans(text: str) -> list[tuple[int, int, Decimal]]:
    """Positions and values of the numbers `numbers()` returns."""
    dated = _date_spans(text)
    return [
        (m.start(), m.end(), _decimal(m.group()))
        for m in _NUMBER.finditer(text)
        if not any(m.start() < end and start < m.end() for start, end, _ in dated)
    ]


def quoted_terms(text: str) -> list[str]:
    """Terms in double quotes ("..." or curly quotes)."""
    found = re.findall(r'"([^"\n]{2,80})"|“([^”\n]{2,80})”', text)
    return [a or b for a, b in found]


def is_live_question(question: str, triggers: Iterable[str]) -> bool:
    """True when the question contains a `live_field_triggers` phrase: whole words or phrases,
    case-insensitive; triggers without letters or digits ("$") match anywhere."""
    text = normalise(question)
    for trigger in triggers:
        phrase = normalise(trigger)
        if not re.search(r"\w", phrase):
            if phrase in text:
                return True
        elif re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text):
            return True
    return False


# --- Checks -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class CheckResult:
    name: str  # "SC-1", "SC-2", "SC-2 clarification", "SC-3"
    passed: bool
    cap: int | None  # the cap applied when failed; None when passed
    detail: str


def _result(name: str, problems: Sequence[str], cap: int, ok: str) -> CheckResult:
    if problems:
        return CheckResult(name, False, cap, "; ".join(problems))
    return CheckResult(name, True, None, ok)


def sc1_citation(
    confidence: int, cited_sources: Sequence[str], source_ids: Iterable[str]
) -> CheckResult:
    """At confidence 100, at least one citation and every cited ID exists in this request."""
    if confidence < 100:
        return CheckResult("SC-1", True, None, "not applicable below 100")
    known = set(source_ids)
    problems = []
    if not cited_sources:
        problems.append("no sources cited")
    unknown = [c for c in cited_sources if c not in known]
    if unknown:
        problems.append(f"cited IDs not in this request: {', '.join(unknown)}")
    return _result("SC-1", problems, CAP_SC1, f"cites {', '.join(cited_sources)}")


def _fmt(value: Decimal) -> str:
    return format(value, "f")


def sc2_grounding(text: str, source_texts: Sequence[str], *, name: str = "SC-2") -> CheckResult:
    """Every number, date and quoted term in `text` appears in `source_texts`."""
    combined = "\n".join(source_texts)
    source_numbers = set(numbers(combined)) | {n for d in dates(combined) for n in _parts(d)}
    source_dates = dates(combined)
    folded = normalise(combined)

    problems = []
    missing_numbers = [n for n in numbers(text) if n not in source_numbers]
    if missing_numbers:
        unique = list(dict.fromkeys(_fmt(n) for n in missing_numbers))
        problems.append(f"numbers not in sources: {', '.join(unique)}")
    missing_dates = [d for d in dates(text) if not any(d.matches(s) for s in source_dates)]
    if missing_dates:
        problems.append(f"dates not in sources: {', '.join(str(d) for d in missing_dates)}")
    missing_terms = [t for t in quoted_terms(text) if normalise(t) not in folded]
    if missing_terms:
        problems.append(f"quoted terms not in sources: {', '.join(missing_terms)}")
    return _result(name, problems, CAP_SC2, "all numbers, dates and quoted terms grounded")


def _parts(d: DateValue) -> list[Decimal]:
    """A source date's parts also count as numbers ("2027" grounded by "2027-03-06")."""
    return [Decimal(p) for p in (d.year, d.month, d.day) if p is not None]


@dataclass(frozen=True)
class LiveValues:
    """Every value live data supplied in this request (tool rows and filled placeholders)."""

    numbers: frozenset[Decimal]
    dates: tuple[DateValue, ...]

    @classmethod
    def of(cls, sources: Iterable[LiveSource], tz_dates: Iterable[date] = ()) -> "LiveValues":
        nums: set[Decimal] = set()
        found: list[DateValue] = [DateValue(d.month, d.day, d.year) for d in tz_dates]
        for source in sources:
            for value in source.values.values():
                if isinstance(value, bool):
                    continue
                if isinstance(value, int | float):
                    nums.add(Decimal(str(value)).normalize())
                else:
                    found.extend(dates(value))
        return cls(frozenset(nums), tuple(found))


def sc3_live_data(
    answer: str,
    question: str,
    live: LiveValues,
    *,
    live_used: bool,
    triggers: Iterable[str],
) -> CheckResult:
    """Prices, fees, discounts, seat counts and dates in `answer` come from live data in this
    request; a question asking for a live value must have used live data."""
    problems = []
    for label, values in (
        ("amounts", money_amounts(answer)),
        ("percentages", percentages(answer)),
        ("seat counts", seat_counts(answer)),
    ):
        missing = list(dict.fromkeys(_fmt(v) for v in values if v not in live.numbers))
        if missing:
            problems.append(f"{label} not from live data: {', '.join(missing)}")
    missing_dates = [d for d in dates(answer) if not any(d.matches(s) for s in live.dates)]
    if missing_dates:
        problems.append(f"dates not from live data: {', '.join(str(d) for d in missing_dates)}")
    if not live_used and is_live_question(question, triggers):
        problems.append("question asks for a live value but no live data was used")
    return _result("SC-3", problems, CAP_SC3, "live values from live data")


def final_confidence(llm_confidence: int, checks: Iterable[CheckResult]) -> int:
    """min(LLM confidence, cap of every failed check); never higher than the LLM's."""
    caps = [c.cap for c in checks if not c.passed and c.cap is not None]
    return min([llm_confidence, *caps])


# --- All checks for one generated answer --------------------------------------------------------


@dataclass(frozen=True)
class SafetyResult:
    final_confidence: int
    checks: tuple[CheckResult, ...]

    @property
    def clarification_ok(self) -> bool:
        return all(c.passed for c in self.checks if c.name == "SC-2 clarification")


def run_checks(
    *,
    question: str,
    answer: str,
    confidence: int,
    cited_sources: Sequence[str],
    clarifying_question: str | None,
    source_texts: Mapping[str, str],
    live: LiveValues,
    live_used: bool,
    triggers: Iterable[str],
) -> SafetyResult:
    """SC-1..SC-3 for one answer. `source_texts`: every source ID in this request → its text.
    A clarifying question may cite nothing, so it is checked against all sources."""
    cited_texts = [source_texts[c] for c in cited_sources if c in source_texts]
    checks = [
        sc1_citation(confidence, cited_sources, source_texts),
        sc2_grounding(answer, cited_texts),
        sc3_live_data(answer, question, live, live_used=live_used, triggers=triggers),
    ]
    if clarifying_question:
        checks.append(
            sc2_grounding(
                clarifying_question, list(source_texts.values()), name="SC-2 clarification"
            )
        )
    return SafetyResult(final_confidence(confidence, checks), tuple(checks))


def live_text(source: LiveSource, tz: tzinfo) -> str:
    values = "; ".join(f"{name} = {value}" for name, value in source.values.items())
    updated = source.updated_at.astimezone(tz).date().isoformat()
    return f"{source.dataset} {source.key}: {values}; updated {updated}"


def collect_sources(
    context: Context, tool_sources: Sequence[LiveSource], tz: tzinfo
) -> tuple[dict[str, str], LiveValues]:
    """Texts of every source in this request (`D#`, `V#`, `L#`) for SC-1/SC-2, and the live
    values for SC-3. A live row's update date counts as a live date, so "(as of 5 January
    2027)" passes."""
    live = [*context.live, *tool_sources]
    texts = {d.id: d.hit.text for d in context.documents}
    texts |= {v.id: f"{v.question}\n{v.answer}" for v in context.verified}
    texts |= {s.id: live_text(s, tz) for s in live}
    updated = [s.updated_at.astimezone(tz).date() for s in live]
    return texts, LiveValues.of(live, updated)
