"""The live report (docs/accuracy-reports.md §2): what real users asked in a date range or in
the last N questions, and how the bot and the review did. Pure: the rows come from
`app/repo/reports.py`, the admin endpoint (`GET /admin/reports/live`) passes them in.

Rates are fractions (0..1) rounded to 4 places, or None when there is nothing to divide by.
Days are calendar days in the business timezone."""

import csv
import io
import math
import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from app.livedata.service import data_as_of, is_stale
from app.repo.live_data import LiveDataset
from app.repo.reports import ActionRow, FreshnessCounts, GroupRow, LogRow

OUTCOMES = ("answered", "verified", "clarified", "fallback", "error", "rate_limited")
SHOWN = ("answered", "verified")
# Final-confidence buckets, highest first: (label, lowest, highest).
BUCKETS: Sequence[tuple[str, int, int]] = (
    ("100", 100, 100),
    ("90-99", 90, 99),
    ("70-89", 70, 89),
    ("50-69", 50, 69),
    ("0-49", 0, 49),
)
NO_CONFIDENCE = "none"  # rate-limited, errors, verified answers: no LLM confidence
TOP = 10
NONE = "\u2013"  # en dash for an empty value in Markdown


# --- the period ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Period:
    kind: Literal["range", "last_n"]
    start: datetime  # inclusive
    end: datetime  # exclusive
    from_day: date | None  # the requested range (kind = range)
    to_day: date | None
    last_n: int | None  # the requested count (kind = last_n)


def day_range(from_day: date, to_day: date, tz: ZoneInfo) -> Period:
    """Whole days `from_day`..`to_day` (inclusive) in the business timezone."""
    start = datetime.combine(from_day, time(0), tzinfo=tz)
    end = datetime.combine(to_day + timedelta(days=1), time(0), tzinfo=tz)
    return Period("range", start, end, from_day, to_day, None)


def last_questions(n: int, rows: Sequence[LogRow], now: datetime) -> Period:
    """The span of the newest `n` questions (oldest first), up to now; review actions in that
    span count. Without any question the span is empty."""
    start = rows[0].created_at if rows else now
    return Period("last_n", start, max(now, start), None, None, n)


# --- the report ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class DayCount:
    day: date
    questions: int


@dataclass(frozen=True)
class Volume:
    questions: int
    sessions: int  # distinct chat sessions
    per_day: list[DayCount]


@dataclass(frozen=True)
class Share:
    name: str
    count: int
    rate: float | None


@dataclass(frozen=True)
class Confidence:
    buckets: list[Share]  # of final confidence, all questions
    llm_100: int  # questions where the LLM said 100
    lowered: int  # ... and the safety checks lowered it
    lowered_rate: float | None  # lowered / llm_100


@dataclass(frozen=True)
class Feedback:
    shown: int  # answers the user saw (answered + verified)
    up: int
    down: int
    down_rate: float | None  # down / shown


@dataclass(frozen=True)
class Review:
    groups_reviewed: int  # distinct groups with a decision in the period
    approved: int
    approved_as_is: int  # the draft was right
    edited: int
    out_of_scope: int
    docs_missing: int
    as_is_rate: float | None  # approved_as_is / approved


@dataclass(frozen=True)
class TopGroup:
    group_id: uuid.UUID
    question: str
    asked: int  # in the period (top asked) or in total (top unanswered)
    ask_count: int  # all time
    review_status: str


@dataclass(frozen=True)
class StaleDataset:
    name: str
    title: str
    as_of: datetime
    days_old: int


@dataclass(frozen=True)
class Freshness:
    stale_days: int  # LIVE_DATA_STALE_DAYS
    stale_datasets: list[StaleDataset]
    stale_group_answers: int
    verified_to_recheck: int


@dataclass(frozen=True)
class Latency:
    outcome: str  # or "all"
    count: int
    p50_ms: int | None
    p95_ms: int | None


@dataclass(frozen=True)
class LiveReport:
    generated_at: datetime
    timezone: str
    period: Period
    volume: Volume
    outcomes: list[Share]
    confidence: Confidence
    feedback: Feedback
    review: Review
    top_asked: list[TopGroup]
    top_unanswered: list[TopGroup]
    freshness: Freshness
    latency: list[Latency]


def rate(part: int, whole: int) -> float | None:
    return None if whole == 0 else round(part / whole, 4)


def percentile(values: Sequence[int], p: float) -> int | None:
    """Nearest-rank percentile (an observed value), None without values."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[rank - 1]


def _days(period: Period, rows: Sequence[LogRow], tz: ZoneInfo) -> list[date]:
    if period.from_day is not None and period.to_day is not None:
        first, last = period.from_day, period.to_day
    elif rows:
        first = rows[0].created_at.astimezone(tz).date()
        last = rows[-1].created_at.astimezone(tz).date()
    else:
        return []
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def volume(period: Period, rows: Sequence[LogRow], tz: ZoneInfo) -> Volume:
    by_day = Counter(r.created_at.astimezone(tz).date() for r in rows)
    return Volume(
        questions=len(rows),
        sessions=len({r.session_id for r in rows if r.session_id is not None}),
        per_day=[DayCount(d, by_day[d]) for d in _days(period, rows, tz)],
    )


def outcomes(rows: Sequence[LogRow]) -> list[Share]:
    counts = Counter(r.outcome for r in rows)
    known = [Share(o, counts[o], rate(counts[o], len(rows))) for o in OUTCOMES]
    other = sorted(set(counts) - set(OUTCOMES))  # not expected; shown rather than hidden
    return known + [Share(o, counts[o], rate(counts[o], len(rows))) for o in other]


def _bucket(final: int | None) -> str:
    if final is not None:
        for label, low, high in BUCKETS:
            if low <= final <= high:
                return label
    return NO_CONFIDENCE


def confidence(rows: Sequence[LogRow]) -> Confidence:
    counts = Counter(_bucket(r.final_confidence) for r in rows)
    labels = [label for label, _, _ in BUCKETS] + [NO_CONFIDENCE]
    said_100 = [r for r in rows if r.llm_confidence == 100]
    lowered = sum(r.final_confidence is not None and r.final_confidence < 100 for r in said_100)
    return Confidence(
        buckets=[Share(label, counts[label], rate(counts[label], len(rows))) for label in labels],
        llm_100=len(said_100),
        lowered=lowered,
        lowered_rate=rate(lowered, len(said_100)),
    )


def feedback(rows: Sequence[LogRow]) -> Feedback:
    shown = [r for r in rows if r.outcome in SHOWN]
    up = sum(r.feedback == 1 for r in shown)
    down = sum(r.feedback == -1 for r in shown)
    return Feedback(shown=len(shown), up=up, down=down, down_rate=rate(down, len(shown)))


def review(actions: Sequence[ActionRow]) -> Review:
    approved = [a for a in actions if a.action == "approved"]
    as_is = sum(a.edited is False for a in approved)
    return Review(
        groups_reviewed=len({a.group_id for a in actions if a.group_id is not None}),
        approved=len(approved),
        approved_as_is=as_is,
        edited=sum(a.edited is True for a in approved),
        out_of_scope=sum(a.action == "out_of_scope" for a in actions),
        docs_missing=sum(a.action == "docs_missing" for a in actions),
        as_is_rate=rate(as_is, len(approved)),
    )


def asked_groups(rows: Sequence[LogRow]) -> list[uuid.UUID]:
    """Ids of the groups asked in the period, most asked first (what `groups()` must load)."""
    counts = Counter(r.group_id for r in rows if r.group_id is not None)
    return [g for g, _ in sorted(counts.items(), key=lambda item: (-item[1], str(item[0])))]


def top_asked(rows: Sequence[LogRow], groups: Iterable[GroupRow]) -> list[TopGroup]:
    counts = Counter(r.group_id for r in rows if r.group_id is not None)
    found = [g for g in groups if counts[g.id] > 0]
    found.sort(key=lambda g: (-counts[g.id], -g.ask_count, g.canonical_question, str(g.id)))
    return [
        TopGroup(g.id, g.canonical_question, counts[g.id], g.ask_count, g.review_status)
        for g in found[:TOP]
    ]


def top_unanswered(groups: Iterable[GroupRow]) -> list[TopGroup]:
    return [
        TopGroup(g.id, g.canonical_question, g.ask_count, g.ask_count, g.review_status)
        for g in list(groups)[:TOP]
    ]


def freshness(
    datasets: Iterable[LiveDataset], counts: FreshnessCounts, now: datetime, stale_days: int
) -> Freshness:
    stale = [
        StaleDataset(d.name, d.definition.title, data_as_of(d), (now - data_as_of(d)).days)
        for d in datasets
        if is_stale(d, now, stale_days)
    ]
    stale.sort(key=lambda s: (s.as_of, s.name))
    return Freshness(stale_days, stale, counts.stale_group_answers, counts.verified_to_recheck)


def latency(rows: Sequence[LogRow]) -> list[Latency]:
    def line(name: str, chosen: Sequence[LogRow]) -> Latency:
        values = [r.latency_ms for r in chosen if r.latency_ms is not None]
        return Latency(name, len(values), percentile(values, 50), percentile(values, 95))

    present = {r.outcome for r in rows}
    ordered = [o for o in OUTCOMES if o in present] + sorted(present - set(OUTCOMES))
    return [line(o, [r for r in rows if r.outcome == o]) for o in ordered] + [line("all", rows)]


def build(
    *,
    period: Period,
    rows: Sequence[LogRow],
    groups: Iterable[GroupRow],
    unanswered: Iterable[GroupRow],
    actions: Sequence[ActionRow],
    datasets: Iterable[LiveDataset],
    counts: FreshnessCounts,
    now: datetime,
    tz: ZoneInfo,
    stale_days: int,
) -> LiveReport:
    return LiveReport(
        generated_at=now,
        timezone=tz.key,
        period=period,
        volume=volume(period, rows, tz),
        outcomes=outcomes(rows),
        confidence=confidence(rows),
        feedback=feedback(rows),
        review=review(actions),
        top_asked=top_asked(rows, groups),
        top_unanswered=top_unanswered(unanswered),
        freshness=freshness(datasets, counts, now, stale_days),
        latency=latency(rows),
    )


# --- export -------------------------------------------------------------------------------------


def pct(value: float | None) -> str:
    return NONE if value is None else f"{value * 100:.1f}%"


def _num(value: int | None) -> str:
    return NONE if value is None else str(value)


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def describe(report: LiveReport) -> str:
    period, tz = report.period, ZoneInfo(report.timezone)
    if period.from_day is not None and period.to_day is not None:
        return f"{period.from_day.isoformat()} to {period.to_day.isoformat()}"
    shown = report.volume.questions
    if shown == 0:
        return f"last {period.last_n} questions (none yet)"
    first = period.start.astimezone(tz).date().isoformat()
    return f"last {shown} questions (since {first})"


def render_markdown(report: LiveReport) -> str:
    tz = ZoneInfo(report.timezone)
    when = report.generated_at.astimezone(tz).strftime("%Y-%m-%d %H:%M")
    v, c, f, r, fr = (
        report.volume,
        report.confidence,
        report.feedback,
        report.review,
        report.freshness,
    )
    lines = [
        f"# Live report \u2014 {describe(report)}",
        "",
        f"Generated {when} ({report.timezone})",
        "",
        "## Volume",
        "",
        f"Questions {v.questions} \u00b7 Sessions {v.sessions}",
        "",
        "| Day | Questions |",
        "|---|---|",
        *[f"| {d.day.isoformat()} | {d.questions} |" for d in v.per_day],
        "",
        "## Outcomes",
        "",
        "| Outcome | Count | Share |",
        "|---|---|---|",
        *[f"| {o.name} | {o.count} | {pct(o.rate)} |" for o in report.outcomes],
        "",
        "## Confidence",
        "",
        "| Final confidence | Count | Share |",
        "|---|---|---|",
        *[f"| {b.name} | {b.count} | {pct(b.rate)} |" for b in c.buckets],
        "",
        f"LLM said 100 on {c.llm_100}; safety checks lowered {c.lowered} of them "
        f"({pct(c.lowered_rate)}).",
        "",
        "## Feedback",
        "",
        f"Shown answers {f.shown} \u00b7 \U0001f44d {f.up} \u00b7 \U0001f44e {f.down} "
        f"\u00b7 \U0001f44e rate {pct(f.down_rate)}",
        "",
        "## Review",
        "",
        f"Groups reviewed {r.groups_reviewed} \u00b7 Approved {r.approved} (as-is "
        f"{r.approved_as_is}, edited {r.edited}; as-is {pct(r.as_is_rate)}) \u00b7 Out of scope "
        f"{r.out_of_scope} \u00b7 Docs missing {r.docs_missing}",
        "",
        "## Top asked",
        "",
        "| Question | Asked in period | Asked in total | Status |",
        "|---|---|---|---|",
        *[
            f"| {_cell(g.question)} | {g.asked} | {g.ask_count} | {g.review_status} |"
            for g in report.top_asked
        ],
        "",
        "## Top unanswered",
        "",
        "| Question | Asked |",
        "|---|---|",
        *[f"| {_cell(g.question)} | {g.ask_count} |" for g in report.top_unanswered],
        "",
        "## Freshness",
        "",
        f"Live data older than {fr.stale_days} days: "
        + (
            ", ".join(f"{s.title} ({s.name}, {s.days_old} days)" for s in fr.stale_datasets)
            or "none"
        ),
        "",
        f"Stale group answers {fr.stale_group_answers} \u00b7 Verified answers to re-check "
        f"{fr.verified_to_recheck}",
        "",
        "## Latency",
        "",
        "| Outcome | n | p50 ms | p95 ms |",
        "|---|---|---|---|",
        *[
            f"| {lat.outcome} | {lat.count} | {_num(lat.p50_ms)} | {_num(lat.p95_ms)} |"
            for lat in report.latency
        ],
        "",
    ]
    return "\n".join(lines)


def csv_rows(report: LiveReport) -> list[tuple[str, str, str]]:
    """(section, metric, value) rows; rates as fractions, empty for none."""

    def val(value: object) -> str:
        return "" if value is None else str(value)

    p, v, c, f, r, fr = (
        report.period,
        report.volume,
        report.confidence,
        report.feedback,
        report.review,
        report.freshness,
    )
    rows: list[tuple[str, str, str]] = [
        ("period", "kind", p.kind),
        ("period", "from", val(p.from_day)),
        ("period", "to", val(p.to_day)),
        ("period", "last_n", val(p.last_n)),
        ("period", "start", p.start.isoformat()),
        ("period", "end", p.end.isoformat()),
        ("period", "generated_at", report.generated_at.isoformat()),
        ("period", "timezone", report.timezone),
        ("volume", "questions", str(v.questions)),
        ("volume", "sessions", str(v.sessions)),
        *[("volume_per_day", d.day.isoformat(), str(d.questions)) for d in v.per_day],
    ]
    for o in report.outcomes:
        rows += [("outcomes", o.name, str(o.count)), ("outcomes", f"{o.name}_rate", val(o.rate))]
    for b in c.buckets:
        rows += [
            ("confidence", b.name, str(b.count)),
            ("confidence", f"{b.name}_rate", val(b.rate)),
        ]
    rows += [
        ("confidence", "llm_100", str(c.llm_100)),
        ("confidence", "lowered", str(c.lowered)),
        ("confidence", "lowered_rate", val(c.lowered_rate)),
        ("feedback", "shown", str(f.shown)),
        ("feedback", "up", str(f.up)),
        ("feedback", "down", str(f.down)),
        ("feedback", "down_rate", val(f.down_rate)),
        ("review", "groups_reviewed", str(r.groups_reviewed)),
        ("review", "approved", str(r.approved)),
        ("review", "approved_as_is", str(r.approved_as_is)),
        ("review", "edited", str(r.edited)),
        ("review", "out_of_scope", str(r.out_of_scope)),
        ("review", "docs_missing", str(r.docs_missing)),
        ("review", "as_is_rate", val(r.as_is_rate)),
    ]
    rows += [("top_asked", g.question, str(g.asked)) for g in report.top_asked]
    rows += [("top_unanswered", g.question, str(g.ask_count)) for g in report.top_unanswered]
    rows += [("freshness", "stale_days", str(fr.stale_days))]
    rows += [("freshness_stale_dataset", s.name, str(s.days_old)) for s in fr.stale_datasets]
    rows += [
        ("freshness", "stale_group_answers", str(fr.stale_group_answers)),
        ("freshness", "verified_to_recheck", str(fr.verified_to_recheck)),
    ]
    for lat in report.latency:
        rows += [
            ("latency", f"{lat.outcome}_count", str(lat.count)),
            ("latency", f"{lat.outcome}_p50_ms", val(lat.p50_ms)),
            ("latency", f"{lat.outcome}_p95_ms", val(lat.p95_ms)),
        ]
    return rows


def render_csv(report: LiveReport) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(("section", "metric", "value"))
    writer.writerows(csv_rows(report))
    return out.getvalue()
