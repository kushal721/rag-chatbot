"""Business insights (docs/accuracy-reports.md §3, FR-21): what visitors ask about, what the
business can't answer yet, when they ask, and whether the bot improves. Pure: the rows come
from `app/repo/reports.py`; the admin endpoint (`GET /admin/insights`) passes them in.

The window is the last `days` whole days in the business timezone, today included; trends
compare it with the `days` before it. Weeks start on Monday."""

import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from app.repo.reports import GroupRow, LogRow

TOP = 10
UNMET = 20
Trend = Literal["new", "up", "down", "same"]


@dataclass(frozen=True)
class Window:
    days: int
    start: datetime  # inclusive, midnight in the business timezone
    end: datetime  # exclusive
    previous_start: datetime  # the comparison window: previous_start..start


def window(days: int, now: datetime, tz: ZoneInfo) -> Window:
    today = now.astimezone(tz).date()
    end = datetime.combine(today + timedelta(days=1), time(0), tzinfo=tz)
    start = datetime.combine(today - timedelta(days=days - 1), time(0), tzinfo=tz)
    previous = datetime.combine(today - timedelta(days=2 * days - 1), time(0), tzinfo=tz)
    return Window(days, start, end, previous)


@dataclass(frozen=True)
class TopQuestion:
    group_id: uuid.UUID
    question: str
    topic: str | None
    review_status: str
    ask_count: int  # all time
    recent: int  # in the window
    previous: int  # in the window before
    trend: Trend


@dataclass(frozen=True)
class Unmet:
    group_id: uuid.UUID
    question: str
    kind: Literal["out_of_scope", "docs_missing"]
    note: str | None
    ask_count: int
    recent: int


@dataclass(frozen=True)
class TopicVolume:
    topic: str | None  # None: groups without a topic
    groups: int  # all time
    questions: int  # in the window
    previous: int
    trend: Trend


@dataclass(frozen=True)
class TopicCount:
    topic: str | None
    questions: int


@dataclass(frozen=True)
class Week:
    week_start: date  # Monday; the first and last week may be partial
    questions: int
    fallback: int
    fallback_rate: float | None  # fallback / questions that reached the bot (not rate-limited)
    by_topic: list[TopicCount]


@dataclass(frozen=True)
class HourCount:
    hour: int  # 0..23 in the business timezone
    questions: int


@dataclass(frozen=True)
class Insights:
    generated_at: datetime
    timezone: str
    days: int
    start: datetime
    end: datetime
    log_retention_days: int  # older questions are deleted: a longer comparison is partial
    top_all_time: list[TopQuestion]
    top_recent: list[TopQuestion]
    unmet_demand: list[Unmet]
    topics: list[TopicVolume]
    weeks: list[Week]
    busiest_hours: list[HourCount]


def trend(recent: int, previous: int) -> Trend:
    if previous == 0 and recent > 0:
        return "new"
    if recent > previous:
        return "up"
    if recent < previous:
        return "down"
    return "same"


def split(rows: Sequence[LogRow], w: Window) -> tuple[list[LogRow], list[LogRow]]:
    """The window's rows and the previous window's."""
    recent = [r for r in rows if w.start <= r.created_at < w.end]
    previous = [r for r in rows if w.previous_start <= r.created_at < w.start]
    return recent, previous


def group_ids(rows: Iterable[LogRow]) -> list[uuid.UUID]:
    """Every group the rows belong to (what `groups()` must load)."""
    return sorted({r.group_id for r in rows if r.group_id is not None}, key=str)


def _counts(rows: Iterable[LogRow]) -> Counter[uuid.UUID]:
    return Counter(r.group_id for r in rows if r.group_id is not None)


def _top(g: GroupRow, recent: Counter[uuid.UUID], previous: Counter[uuid.UUID]) -> TopQuestion:
    return TopQuestion(
        g.id,
        g.canonical_question,
        g.topic,
        g.review_status,
        g.ask_count,
        recent[g.id],
        previous[g.id],
        trend(recent[g.id], previous[g.id]),
    )


def top_all_time(
    top: Iterable[GroupRow], recent: Sequence[LogRow], previous: Sequence[LogRow]
) -> list[TopQuestion]:
    now, before = _counts(recent), _counts(previous)
    return [_top(g, now, before) for g in list(top)[:TOP]]


def top_recent(
    groups: Mapping[uuid.UUID, GroupRow], recent: Sequence[LogRow], previous: Sequence[LogRow]
) -> list[TopQuestion]:
    now, before = _counts(recent), _counts(previous)
    found = [groups[g] for g in now if g in groups]
    found.sort(key=lambda g: (-now[g.id], -g.ask_count, g.canonical_question, str(g.id)))
    return [_top(g, now, before) for g in found[:TOP]]


def unmet_demand(unmet: Iterable[GroupRow], recent: Sequence[LogRow]) -> list[Unmet]:
    now = _counts(recent)
    return [
        Unmet(
            g.id,
            g.canonical_question,
            "out_of_scope" if g.review_status == "out_of_scope" else "docs_missing",
            g.admin_note,
            g.ask_count,
            now[g.id],
        )
        for g in list(unmet)[:UNMET]
    ]


def _topic_of(rows: Iterable[LogRow], groups: Mapping[uuid.UUID, GroupRow]) -> Counter[str | None]:
    """Questions per topic; questions without a group (rate-limited, errors) are left out."""
    return Counter(
        groups[r.group_id].topic for r in rows if r.group_id is not None and r.group_id in groups
    )


def _topic_key(topic: str | None) -> tuple[bool, str]:
    return (topic is None, topic or "")


def topics(
    counts: Mapping[str | None, int],
    groups: Mapping[uuid.UUID, GroupRow],
    recent: Sequence[LogRow],
    previous: Sequence[LogRow],
) -> list[TopicVolume]:
    now, before = _topic_of(recent, groups), _topic_of(previous, groups)
    names = sorted(set(counts) | set(now) | set(before), key=_topic_key)
    out = [
        TopicVolume(t, counts.get(t, 0), now[t], before[t], trend(now[t], before[t])) for t in names
    ]
    out.sort(key=lambda v: (-v.questions, *_topic_key(v.topic)))
    return out


def weeks(
    recent: Sequence[LogRow], groups: Mapping[uuid.UUID, GroupRow], w: Window, tz: ZoneInfo
) -> list[Week]:
    first = w.start.astimezone(tz).date()
    last = (w.end - timedelta(microseconds=1)).astimezone(tz).date()
    monday = first - timedelta(days=first.weekday())
    out = []
    while monday <= last:
        lo = max(monday, first)
        hi = min(monday + timedelta(days=6), last)
        rows = [r for r in recent if lo <= r.created_at.astimezone(tz).date() <= hi]
        reached = [r for r in rows if r.outcome != "rate_limited"]
        fallback = sum(r.outcome == "fallback" for r in reached)
        by_topic = _topic_of(rows, groups)
        out.append(
            Week(
                week_start=monday,
                questions=len(rows),
                fallback=fallback,
                fallback_rate=None if not reached else round(fallback / len(reached), 4),
                by_topic=[TopicCount(t, by_topic[t]) for t in sorted(by_topic, key=_topic_key)],
            )
        )
        monday += timedelta(days=7)
    return out


def busiest_hours(recent: Iterable[LogRow], tz: ZoneInfo) -> list[HourCount]:
    counts = Counter(r.created_at.astimezone(tz).hour for r in recent)
    return [HourCount(h, counts[h]) for h in range(24)]


def build(
    *,
    w: Window,
    rows: Sequence[LogRow],
    groups: Iterable[GroupRow],
    top: Iterable[GroupRow],
    unmet: Iterable[GroupRow],
    topic_counts: Mapping[str | None, int],
    now: datetime,
    tz: ZoneInfo,
    log_retention_days: int,
) -> Insights:
    """`rows`: the log from `w.previous_start` to `w.end`; `groups`: the groups they belong to."""
    recent, previous = split(rows, w)
    by_id = {g.id: g for g in groups}
    return Insights(
        generated_at=now,
        timezone=tz.key,
        days=w.days,
        start=w.start,
        end=w.end,
        log_retention_days=log_retention_days,
        top_all_time=top_all_time(top, recent, previous),
        top_recent=top_recent(by_id, recent, previous),
        unmet_demand=unmet_demand(unmet, recent),
        topics=topics(topic_counts, by_id, recent, previous),
        weeks=weeks(recent, by_id, w, tz),
        busiest_hours=busiest_hours(recent, tz),
    )
