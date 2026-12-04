"""Business insights maths (app/reports/insights.py, #31)."""

import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.repo.reports import GroupRow, LogRow
from app.reports import insights as ins

KTM = ZoneInfo("Asia/Kathmandu")
NOW = datetime(2027, 1, 9, 10, 0, tzinfo=KTM)  # a Saturday
G1, G2, G3 = uuid.UUID(int=1), uuid.UUID(int=2), uuid.UUID(int=3)


def row(at: datetime, group: uuid.UUID | None = None, outcome: str = "answered") -> LogRow:
    return LogRow(at, "s", outcome, 100, 100, None, 10, group)


def grp(
    gid: uuid.UUID,
    question: str,
    asks: int,
    *,
    topic: str | None = None,
    status: str = "needs_review",
    flags: tuple[str, ...] = (),
    note: str | None = None,
) -> GroupRow:
    return GroupRow(gid, question, asks, NOW, status, flags, topic, note)


def test_window_is_whole_days_with_a_previous_window() -> None:
    w = ins.window(7, NOW, KTM)
    assert w.start == datetime(2027, 1, 3, tzinfo=KTM)
    assert w.end == datetime(2027, 1, 10, tzinfo=KTM)
    assert w.previous_start == datetime(2026, 12, 27, tzinfo=KTM)
    one = ins.window(1, NOW, KTM)
    assert (one.start, one.previous_start) == (
        datetime(2027, 1, 9, tzinfo=KTM),
        datetime(2027, 1, 8, tzinfo=KTM),
    )


@pytest.mark.parametrize(
    ("recent", "previous", "expected"),
    [(3, 0, "new"), (0, 0, "same"), (5, 2, "up"), (1, 4, "down"), (2, 2, "same")],
)
def test_trend(recent: int, previous: int, expected: str) -> None:
    assert ins.trend(recent, previous) == expected


def test_split_and_group_ids() -> None:
    w = ins.window(7, NOW, KTM)
    rows = [
        row(w.previous_start - timedelta(seconds=1), G1),  # too old: ignored
        row(w.previous_start, G2),
        row(w.start - timedelta(seconds=1), G2),
        row(w.start, G1),
        row(NOW, None, "rate_limited"),
    ]
    recent, previous = ins.split(rows, w)
    assert ([r.created_at for r in recent], len(previous)) == ([w.start, NOW], 2)
    assert ins.group_ids(rows) == [G1, G2]


def test_top_lists_with_trends() -> None:
    w = ins.window(7, NOW, KTM)
    recent = [row(NOW, G2), row(NOW, G2), row(NOW, G1), row(NOW, G3)]
    previous = [row(w.start - timedelta(days=1), G1)] * 3
    groups = {
        G1: grp(G1, "ABC price?", 40, topic="prices", status="approved"),
        G2: grp(G2, "Drone?", 5),
        G3: grp(G3, "Mustang?", 9),
    }
    top = ins.top_recent(groups, recent, previous)
    assert [(t.question, t.recent, t.previous, t.trend) for t in top] == [
        ("Drone?", 2, 0, "new"),
        ("ABC price?", 1, 3, "down"),  # ties: more asked in total first
        ("Mustang?", 1, 0, "new"),
    ]
    assert (top[1].topic, top[1].review_status, top[1].ask_count) == ("prices", "approved", 40)

    all_time = ins.top_all_time([groups[G1], groups[G3]], recent, previous)
    assert [(t.question, t.recent, t.trend) for t in all_time] == [
        ("ABC price?", 1, "down"),
        ("Mustang?", 1, "new"),
    ]


def test_top_lists_stop_at_ten() -> None:
    ids = [uuid.UUID(int=i) for i in range(1, 13)]
    groups = {g: grp(g, f"Q{i}?", i) for i, g in enumerate(ids, 1)}
    recent = [row(NOW, g) for g in ids]
    assert len(ins.top_recent(groups, recent, [])) == 10
    assert len(ins.top_all_time(groups.values(), recent, [])) == 10


def test_unmet_demand_kinds() -> None:
    unmet = [
        grp(G1, "Mustang trek?", 41, status="out_of_scope", note="Not offered"),
        grp(G2, "Vegan food?", 6, flags=("docs_missing",), note="Add to FAQ"),
    ]
    out = ins.unmet_demand(unmet, [row(NOW, G2)])
    assert [(u.question, u.kind, u.note, u.ask_count, u.recent) for u in out] == [
        ("Mustang trek?", "out_of_scope", "Not offered", 41, 0),
        ("Vegan food?", "docs_missing", "Add to FAQ", 6, 1),
    ]


def test_topics_volume_and_trend() -> None:
    w = ins.window(7, NOW, KTM)
    groups = {
        G1: grp(G1, "a", 1, topic="prices"),
        G2: grp(G2, "b", 1, topic="permits"),
        G3: grp(G3, "c", 1),
    }
    recent = [row(NOW, G1), row(NOW, G1), row(NOW, G3), row(NOW, None)]
    previous = [row(w.start - timedelta(days=1), G2)]
    counts = {"prices": 3, "permits": 1, "gear": 2, None: 5}
    out = ins.topics(counts, groups, recent, previous)
    assert [(t.topic, t.groups, t.questions, t.previous, t.trend) for t in out] == [
        ("prices", 3, 2, 0, "new"),
        (None, 5, 1, 0, "new"),
        ("gear", 2, 0, 0, "same"),
        ("permits", 1, 0, 1, "down"),
    ]


def test_weeks_start_on_monday_with_fallback_rate() -> None:
    w = ins.window(14, NOW, KTM)  # 2026-12-27 (Sunday) .. 2027-01-09 (Saturday)
    groups = {G1: grp(G1, "a", 1, topic="prices"), G2: grp(G2, "b", 1)}
    recent = [
        row(datetime(2026, 12, 27, 12, 0, tzinfo=KTM), G1, "fallback"),
        row(datetime(2026, 12, 28, 9, 0, tzinfo=KTM), G1, "answered"),
        row(datetime(2026, 12, 29, 9, 0, tzinfo=KTM), G2, "fallback"),
        row(datetime(2026, 12, 29, 9, 5, tzinfo=KTM), None, "rate_limited"),
        row(datetime(2027, 1, 8, 9, 0, tzinfo=KTM), G2, "verified"),
    ]
    weeks = ins.weeks(recent, groups, w, KTM)
    assert [w_.week_start for w_ in weeks] == [
        date(2026, 12, 21),
        date(2026, 12, 28),
        date(2027, 1, 4),
    ]
    first, second, third = weeks
    assert (first.questions, first.fallback, first.fallback_rate) == (1, 1, 1.0)
    # The rate-limited question never reached the bot: not in the rate.
    assert (second.questions, second.fallback, second.fallback_rate) == (3, 1, 0.5)
    assert [(t.topic, t.questions) for t in second.by_topic] == [("prices", 1), (None, 1)]
    assert (third.questions, third.fallback_rate) == (1, 0.0)
    empty = ins.weeks([], groups, ins.window(1, NOW, KTM), KTM)
    assert [(e.week_start, e.questions, e.fallback_rate) for e in empty] == [
        (date(2027, 1, 4), 0, None)
    ]


def test_busiest_hours_in_business_time() -> None:
    # 03:00 UTC is 08:45 in Kathmandu.
    recent = [row(datetime(2027, 1, 9, 3, 0, tzinfo=UTC))] * 2 + [row(NOW)]
    hours = ins.busiest_hours(recent, KTM)
    assert len(hours) == 24
    assert (hours[8].questions, hours[10].questions, hours[0].questions) == (2, 1, 0)


def test_build() -> None:
    w = ins.window(7, NOW, KTM)
    rows = [row(w.previous_start, G1), row(NOW, G1, "fallback"), row(NOW, G2)]
    groups = [grp(G1, "ABC?", 9, topic="prices"), grp(G2, "Vegan?", 2, flags=("docs_missing",))]
    result = ins.build(
        w=w,
        rows=rows,
        groups=groups,
        top=groups,
        unmet=[groups[1]],
        topic_counts={"prices": 1, None: 1},
        now=NOW,
        tz=KTM,
        log_retention_days=90,
    )
    assert (result.days, result.timezone, result.log_retention_days) == (7, "Asia/Kathmandu", 90)
    assert [t.trend for t in result.top_recent] == ["same", "new"]
    assert [u.kind for u in result.unmet_demand] == ["docs_missing"]
    assert [(t.topic, t.questions) for t in result.topics] == [("prices", 1), (None, 1)]
    assert sum(wk.questions for wk in result.weeks) == 2
    assert sum(h.questions for h in result.busiest_hours) == 2
