"""Verified-answer matching, placeholder filling and template validation (pure).

answer-pipeline.md steps 2-3 and section 6, ADR-0005, ADR-0008.

- Placeholders: `{dataset.field:key}` or `{dataset.field:key|format}`, filled from a live-data
  snapshot. Formats: `usd` ("USD 1,450"), `npr` ("NPR 3,000"), `percent` ("10%"), `number`
  ("1,450"), `date` ("6 March 2027"). Without a format the value is written as stored. A
  rendered answer that used live values gets "(as of <oldest updated_at date>)".
- `select_verified`: the direct answer (step 2) or up to 3 context answers with their filled
  values as `L#` sources (step 3); answers with an unresolved placeholder are left out and
  returned for `needs_recheck` (`missing_live_field`).
- `validate_template` / `auto_convert`: templates never contain literal live values.
"""

import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, tzinfo
from decimal import Decimal
from typing import Literal

from app.livedata.service import LiveSnapshot
from app.livedata.tools import LiveSource
from app.pipeline.entities import compare, extract_entities
from app.pipeline.generate import VerifiedContext
from app.pipeline.safety import DateValue, LiveLiteral, live_literals, number_spans
from app.repo.live_data import DatasetDef, Scalar
from app.repo.verified import VerifiedMatch

PLACEHOLDER = re.compile(
    r"\{(?P<dataset>[a-z][a-z0-9_]*)\.(?P<field>[a-z][a-z0-9_]*):(?P<key>[a-z0-9][a-z0-9_-]*)"
    r"(?:\|(?P<fmt>[a-z_]+))?\}"
)
FORMATS = ("usd", "npr", "percent", "number", "date")
MAX_CONTEXT_ANSWERS = 3


@dataclass(frozen=True)
class Placeholder:
    text: str
    start: int
    end: int
    dataset: str
    field: str
    key: str
    fmt: str | None

    @property
    def fact_id(self) -> str:
        return f"{self.dataset}:{self.key}:{self.field}"


def placeholders(template: str) -> list[Placeholder]:
    return [
        Placeholder(m.group(), m.start(), m.end(), m["dataset"], m["field"], m["key"], m["fmt"])
        for m in PLACEHOLDER.finditer(template)
    ]


def placeholder_datasets(templates: Sequence[str]) -> set[str]:
    """Data sets the templates refer to (what `load_snapshot` needs)."""
    return {p.dataset for t in templates for p in placeholders(t)}


def _long_date(d: date) -> str:
    return f"{d.day} {d:%B %Y}"


def _money(value: int | float) -> str:
    return f"{value:,}" if isinstance(value, int) else f"{value:,.2f}"


def format_value(value: Scalar, fmt: str | None) -> str | None:
    """`value` written in `fmt`, or None when the format doesn't fit the value."""
    is_number = isinstance(value, int | float) and not isinstance(value, bool)
    if fmt is None:
        return str(value)
    if fmt in ("usd", "npr") and is_number:
        return f"{fmt.upper()} {_money(value)}"  # type: ignore[arg-type]
    if fmt == "percent" and is_number:
        return f"{value:g}%"
    if fmt == "number" and is_number:
        return f"{value:,}"
    if fmt == "date" and isinstance(value, str):
        try:
            return _long_date(date.fromisoformat(value))
        except ValueError:
            return None
    return None


def _lookup(placeholder: Placeholder, snapshot: LiveSnapshot) -> tuple[Scalar, datetime] | None:
    fact = snapshot.get(placeholder.dataset, {}).get(placeholder.key)
    if fact is None or placeholder.field not in fact.values:
        return None
    return fact.values[placeholder.field], fact.updated_at


def _problem(placeholder: Placeholder, snapshot: LiveSnapshot) -> str | None:
    """Why the placeholder can't be filled, or None."""
    if placeholder.fmt is not None and placeholder.fmt not in FORMATS:
        return f"unknown format {placeholder.fmt!r} (use {', '.join(FORMATS)})"
    rows = snapshot.get(placeholder.dataset)
    if rows is None:
        return f"unknown data set {placeholder.dataset!r}"
    if placeholder.key not in rows:
        return f"no row {placeholder.key!r} in {placeholder.dataset}"
    found = _lookup(placeholder, snapshot)
    if found is None:
        return f"no value for {placeholder.field!r} in {placeholder.dataset} {placeholder.key}"
    if format_value(found[0], placeholder.fmt) is None:
        return f"format {placeholder.fmt!r} doesn't fit the value {found[0]!r}"
    return None


@dataclass(frozen=True)
class Filled:
    placeholder: Placeholder
    value: Scalar
    updated_at: datetime


@dataclass(frozen=True)
class Rendered:
    text: str  # with values filled and "(as of ...)" added; unresolved placeholders left as-is
    filled: tuple[Filled, ...]
    unresolved: tuple[Placeholder, ...]
    as_of: date | None  # oldest update date of the filled values, in the business time zone

    @property
    def ok(self) -> bool:
        return not self.unresolved


def _with_as_of(text: str, as_of: date) -> str:
    note = f" (as of {_long_date(as_of)})"
    stripped = text.rstrip()
    if stripped and stripped[-1] in ".!?":
        return stripped[:-1] + note + stripped[-1]
    return stripped + note


def render(template: str, snapshot: LiveSnapshot, tz: tzinfo) -> Rendered:
    """Fill every placeholder in `template` from `snapshot`."""
    filled: list[Filled] = []
    unresolved: list[Placeholder] = []
    parts: list[str] = []
    last = 0
    for p in placeholders(template):
        parts.append(template[last : p.start])
        last = p.end
        found = _lookup(p, snapshot)
        text = None if found is None else format_value(found[0], p.fmt)
        if found is None or text is None or _problem(p, snapshot) is not None:
            unresolved.append(p)
            parts.append(p.text)
            continue
        filled.append(Filled(p, found[0], found[1]))
        parts.append(text)
    parts.append(template[last:])
    text = "".join(parts)
    as_of = min((f.updated_at.astimezone(tz).date() for f in filled), default=None)
    if as_of is not None and not unresolved:
        text = _with_as_of(text, as_of)
    return Rendered(text, tuple(filled), tuple(unresolved), as_of)


# --- Steps 2 and 3: choosing verified answers ---------------------------------------------------


@dataclass(frozen=True)
class DirectAnswer:
    match: VerifiedMatch
    rendered: Rendered


@dataclass(frozen=True)
class VerifiedSelection:
    direct: DirectAnswer | None = None
    context: list[VerifiedContext] = field(default_factory=list)  # V1, V2, ...
    context_matches: list[VerifiedMatch] = field(default_factory=list)  # same order as context
    live: list[LiveSource] = field(default_factory=list)  # L1, L2, ...: filled placeholders
    recheck: list[uuid.UUID] = field(default_factory=list)  # unresolved: missing_live_field


def select_verified(
    question: str,
    matches: Sequence[VerifiedMatch],
    snapshot: LiveSnapshot,
    *,
    entities: Mapping[str, Sequence[str]],
    direct_threshold: float,
    context_threshold: float,
    tz: tzinfo,
) -> VerifiedSelection:
    """Step 2 (direct) and the verified part of step 3 (context), with the entity guard.

    Candidates are checked most similar first. The first one at or above the direct threshold
    whose guard result is `same` is filled: resolved → returned directly; unresolved →
    flagged and not used. Other candidates at or above the context threshold whose guard
    result is `same` or `subset` become context sources (up to 3). `conflict` is never used.
    """
    asked = extract_entities(question, entities)
    selection = VerifiedSelection()
    direct_checked = False
    for match in sorted(matches, key=lambda m: -m.similarity):
        guard = compare(asked, extract_entities(match.answer.question, entities))
        if guard == "conflict":
            continue
        if not direct_checked and match.similarity >= direct_threshold and guard == "same":
            direct_checked = True
            rendered = render(match.answer.answer_template, snapshot, tz)
            if rendered.ok:
                return VerifiedSelection(direct=DirectAnswer(match, rendered))
            selection.recheck.append(match.answer.id)
            continue
        if match.similarity < context_threshold or len(selection.context) >= MAX_CONTEXT_ANSWERS:
            continue
        rendered = render(match.answer.answer_template, snapshot, tz)
        if rendered.ok:
            _add_context(selection, match, rendered)
        else:
            selection.recheck.append(match.answer.id)
    return selection


def _add_context(selection: VerifiedSelection, match: VerifiedMatch, rendered: Rendered) -> None:
    v_id = f"V{len(selection.context) + 1}"
    selection.context.append(VerifiedContext(v_id, match.answer.question, rendered.text))
    selection.context_matches.append(match)
    seen: set[str] = set()
    for f in rendered.filled:
        if f.placeholder.fact_id in seen:
            continue
        seen.add(f.placeholder.fact_id)
        selection.live.append(
            LiveSource(
                id=f"L{len(selection.live) + 1}",
                dataset=f.placeholder.dataset,
                title=f.placeholder.dataset,
                key=f.placeholder.key,
                values={f.placeholder.field: f.value},
                updated_at=f.updated_at,
                filled_in=v_id,
            )
        )


# --- Templates never contain literal live values (section 6) -------------------------------------

IssueKind = Literal["money", "percent", "date", "seats", "live_value", "placeholder"]


@dataclass(frozen=True)
class TemplateIssue:
    text: str
    start: int
    end: int
    kind: IssueKind
    suggestion: str | None  # replacement text for [start, end), when one live value matches
    message: str


@dataclass(frozen=True)
class _Fact:
    dataset: str
    key: str
    field: str
    value: Scalar
    type: str | None = None  # field type when the definitions are known
    unit: str | None = None

    def placeholder(self, fmt: str | None = None) -> str:
        suffix = f"|{fmt}" if fmt else ""
        return f"{{{self.dataset}.{self.field}:{self.key}{suffix}}}"


Definitions = Mapping[str, DatasetDef]


def _facts(snapshot: LiveSnapshot, definitions: Definitions | None = None) -> list[_Fact]:
    facts = []
    for dataset, rows in snapshot.items():
        definition = (definitions or {}).get(dataset)
        for key, fact in rows.items():
            for name, value in fact.values.items():
                f = definition.field(name) if definition else None
                facts.append(
                    _Fact(dataset, key, name, value, f.type if f else None, f.unit if f else None)
                )
    return facts


def _fits(kind: str | None, fact: _Fact) -> bool:
    """Whether a literal of `kind` can come from `fact`'s field (any field when untyped)."""
    if fact.type is None or kind is None:
        return True
    if kind == "money":
        return fact.type == "money"
    if kind == "percent":
        return fact.type == "number" and fact.unit == "%"
    if kind == "date":
        return fact.type == "date"
    if kind == "seats":
        return fact.type == "int"
    if kind == "number":  # a bare number: not a percentage or a date
        return fact.type in ("int", "money") or (fact.type == "number" and fact.unit != "%")
    return True


def _parse_fact_id(fact_id: str) -> tuple[str, str, str] | None:
    parts = fact_id.split(":")
    return (parts[0], parts[1], parts[2]) if len(parts) == 3 else None


def _draft_facts(facts: Sequence[_Fact], draft_live_facts: Sequence[str]) -> list[_Fact]:
    wanted = {p for f in draft_live_facts if (p := _parse_fact_id(f))}
    return [f for f in facts if (f.dataset, f.key, f.field) in wanted]


def _entity_facts(facts: Sequence[_Fact], entity_keys: frozenset[str]) -> list[_Fact]:
    """Facts of rows keyed by an entity: key `abc`, or `abc-...` (departures)."""
    return [f for f in facts if any(f.key == e or f.key.startswith(f"{e}-") for e in entity_keys)]


def _numeric(value: Scalar) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return Decimal(str(value)).normalize()


def _fact_date(value: Scalar) -> DateValue | None:
    if not isinstance(value, str):
        return None
    try:
        d = date.fromisoformat(value)
    except ValueError:
        return None
    return DateValue(d.month, d.day, d.year)


def _matching(
    value: Decimal | DateValue, facts: Sequence[_Fact], kind: str | None = None
) -> list[_Fact]:
    facts = [f for f in facts if _fits(kind, f)]
    if isinstance(value, DateValue):
        return [f for f in facts if (d := _fact_date(f.value)) and value.matches(d)]
    return [f for f in facts if _numeric(f.value) == value]


_USD = {"$", "US$", "USD", "DOLLAR", "DOLLARS"}
_NPR = {"NPR", "RS", "NRS", "RUPEE", "RUPEES"}


def _replacement(text: str, literal: LiveLiteral | None, fact: _Fact) -> str:
    """Placeholder text that replaces `literal` (or a bare number) with `fact`."""
    if literal is None or literal.kind == "seats":
        if literal is None:
            return fact.placeholder()
        before = text[literal.start : literal.number_start]
        after = text[literal.number_end : literal.end]
        return before + fact.placeholder() + after
    if literal.kind == "money":
        currency = (literal.currency or "").upper()
        fmt = "usd" if currency in _USD else "npr" if currency in _NPR else None
        return fact.placeholder(fmt)
    return fact.placeholder("percent" if literal.kind == "percent" else "date")


def _mask_placeholders(template: str) -> str:
    return PLACEHOLDER.sub(lambda m: " " * len(m.group()), template)


def _bare_numbers(masked: str, literals: Sequence[LiveLiteral]) -> list[tuple[int, int, Decimal]]:
    return [
        (a, b, v)
        for a, b, v in number_spans(masked)
        if not any(a < lit.end and lit.start < b for lit in literals)
    ]


def _unique(
    value: Decimal | DateValue, *tiers: Sequence[_Fact], kind: str | None = None
) -> _Fact | None:
    """The single matching fact in the first tier that has any match."""
    for tier in tiers:
        found = {(f.dataset, f.key, f.field): f for f in _matching(value, tier, kind)}
        if found:
            return next(iter(found.values())) if len(found) == 1 else None
    return None


def validate_template(
    template: str,
    question: str,
    snapshot: LiveSnapshot,
    draft_live_facts: Sequence[str],
    entities: Mapping[str, Sequence[str]],
    definitions: Definitions | None = None,
) -> list[TemplateIssue]:
    """Every problem that stops `template` being saved, in order of position (empty = valid).

    Rejected: placeholders that don't resolve; money, percentages, dates and seat counts
    written out; any other number equal to a current live value of a row in the draft's
    `live_facts_used` or keyed by an entity the question names ("10 days" when days:abc = 10).
    Altitudes, distances and other numbers are allowed. With the data set `definitions`,
    a suggestion only uses a field of the literal's kind (money → money field, "10%" → a
    number field with unit %, date → date field, seats → int field).
    """
    issues = [
        TemplateIssue(p.text, p.start, p.end, "placeholder", None, problem)
        for p in placeholders(template)
        if (problem := _problem(p, snapshot)) is not None
    ]
    everything = _facts(snapshot, definitions)
    relevant = [
        *_draft_facts(everything, draft_live_facts),
        *_entity_facts(everything, extract_entities(question, entities)),
    ]
    masked = _mask_placeholders(template)
    literals = live_literals(masked)
    for lit in literals:
        fact = _unique(lit.value, relevant, everything, kind=lit.kind)
        issues.append(
            TemplateIssue(
                template[lit.start : lit.end],
                lit.start,
                lit.end,
                lit.kind,
                None if fact is None else _replacement(template, lit, fact),
                f"{lit.kind} written out; live values must be placeholders",
            )
        )
    for a, b, value in _bare_numbers(masked, literals):
        if _matching(value, relevant, "number"):
            fact = _unique(value, relevant, kind="number")
            issues.append(
                TemplateIssue(
                    template[a:b],
                    a,
                    b,
                    "live_value",
                    None if fact is None else fact.placeholder(),
                    "equals a current live value; use a placeholder",
                )
            )
    return sorted(issues, key=lambda i: i.start)


@dataclass(frozen=True)
class Conversion:
    template: str
    replaced: list[tuple[str, str]]  # (literal as written, placeholder text)


def auto_convert(
    template: str,
    snapshot: LiveSnapshot,
    draft_live_facts: Sequence[str],
    definitions: Definitions | None = None,
) -> Conversion:
    """Replace literals that exactly match one value in the draft's `live_facts_used` with its
    placeholder ("USD 950" → "{trek_prices.price_usd:abc|usd}"). Anything ambiguous or not in
    `live_facts_used` is left for `validate_template` to report."""
    candidates = _draft_facts(_facts(snapshot, definitions), draft_live_facts)
    masked = _mask_placeholders(template)
    literals = live_literals(masked)
    edits: list[tuple[int, int, str]] = []
    for lit in literals:
        if fact := _unique(lit.value, candidates, kind=lit.kind):
            edits.append((lit.start, lit.end, _replacement(template, lit, fact)))
    for a, b, value in _bare_numbers(masked, literals):
        if fact := _unique(value, candidates, kind="number"):
            edits.append((a, b, fact.placeholder()))
    replaced: list[tuple[str, str]] = []
    for start, end, text in sorted(edits, reverse=True):
        replaced.append((template[start:end], text))
        template = template[:start] + text + template[end:]
    return Conversion(template, list(reversed(replaced)))
