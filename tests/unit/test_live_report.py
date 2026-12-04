"""The live report maths and export (app/reports/live_report.py, #30)."""

import csv
import io
import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.repo.live_data import DatasetDef, FieldDef, LiveDataset
from app.repo.reports import ActionRow, FreshnessCounts, GroupRow, LogRow
from app.reports import live_report as lr

KTM = ZoneInfo("Asia/Kathmandu")
NOW = datetime(2027, 1, 9, 10, 0, tzinfo=KTM)
G1, G2, G3 = uuid.UUID(int=1), uuid.UUID(int=2), uuid.UUID(int=3)


def row(
    at: datetime = NOW,
    outcome: str = "fallback",
    *,
    session: str | None = "s1",
    llm: int | None = 100,
    final: int | None = 70,
    feedback: int | None = None,
    latency: int | None = 100,
    group: uuid.UUID | None = None,
) -> LogRow:
    return LogRow(at, session, outcome, llm, final, feedback, latency, group)


def grp(gid: uuid.UUID, question: str, asks: int, status: str = "needs_review") -> GroupRow:
    return GroupRow(gid, question, asks, NOW, status, ())


def dataset(name: str, updated: datetime, *, synced: datetime | None = None) -> LiveDataset:
    return LiveDataset(
        uuid.uuid4(),
        DatasetDef(name, name.replace("_", " ").title(), "key", (FieldDef("v", "text"),)),
        "sheet" if synced else "manual",
        updated,
        last_synced_at=synced,
    )


# --- period ---------------------------------------------------------------------------------


def test_day_range_is_whole_business_days() -> None:
    p = lr.day_range(date(2027, 1, 1), date(2027, 1, 3), KTM)
    assert (p.kind, p.from_day, p.to_day, p.last_n) == (
        "range",
        date(2027, 1, 1),
        date(2027, 1, 3),
        None,
    )
    assert p.start == datetime(2027, 1, 1, tzinfo=KTM)
    assert p.end == datetime(2027, 1, 4, tzinfo=KTM)
    assert p.start.astimezone(UTC) == datetime(2026, 12, 31, 18, 15, tzinfo=UTC)


def test_last_questions_spans_from_the_oldest_to_now() -> None:
    rows = [row(NOW - timedelta(days=3)), row(NOW - timedelta(hours=1))]
    p = lr.last_questions(500, rows, NOW)
    assert (p.kind, p.last_n, p.start, p.end) == ("last_n", 500, NOW - timedelta(days=3), NOW)
    empty = lr.last_questions(5, [], NOW)
    assert (empty.start, empty.end) == (NOW, NOW)


# --- sections -------------------------------------------------------------------------------


def test_volume_fills_empty_days_in_business_time() -> None:
    period = lr.day_range(date(2027, 1, 7), date(2027, 1, 9), KTM)
    # 18:30 UTC on the 6th is 00:15 on the 7th in Kathmandu.
    rows = [
        row(datetime(2027, 1, 6, 18, 30, tzinfo=UTC), session="a"),
        row(datetime(2027, 1, 9, 9, 0, tzinfo=KTM), session="a"),
        row(datetime(2027, 1, 9, 9, 5, tzinfo=KTM), session=None),
        row(datetime(2027, 1, 9, 9, 6, tzinfo=KTM), session="b"),
    ]
    v = lr.volume(period, rows, KTM)
    assert (v.questions, v.sessions) == (4, 2)
    assert [(d.day.day, d.questions) for d in v.per_day] == [(7, 1), (8, 0), (9, 3)]


def test_volume_of_last_n_uses_the_days_of_its_rows() -> None:
    rows = [row(NOW - timedelta(days=2)), row(NOW)]
    p = lr.last_questions(2, rows, NOW)
    assert [d.day for d in lr.volume(p, rows, KTM).per_day] == [
        date(2027, 1, 7),
        date(2027, 1, 8),
        date(2027, 1, 9),
    ]
    assert lr.volume(lr.last_questions(2, [], NOW), [], KTM).per_day == []


def test_outcomes_lists_all_in_order_with_rates() -> None:
    rows = [row(outcome="answered")] * 3 + [row(outcome="fallback")] + [row(outcome="odd")]
    shares = lr.outcomes(rows)
    assert [(s.name, s.count, s.rate) for s in shares] == [
        ("answered", 3, 0.6),
        ("verified", 0, 0.0),
        ("clarified", 0, 0.0),
        ("fallback", 1, 0.2),
        ("error", 0, 0.0),
        ("rate_limited", 0, 0.0),
        ("odd", 1, 0.2),
    ]
    assert all(s.rate is None for s in lr.outcomes([]))


def test_confidence_buckets_and_lowered() -> None:
    rows = [
        row(final=100),
        row(final=99),
        row(final=90),
        row(final=89),
        row(final=70),
        row(final=69),
        row(final=50),
        row(final=49),
        row(final=0),
        row(llm=None, final=None, outcome="rate_limited"),
        row(llm=80, final=40),
    ]
    c = lr.confidence(rows)
    assert [(b.name, b.count) for b in c.buckets] == [
        ("100", 1),
        ("90-99", 2),
        ("70-89", 2),
        ("50-69", 2),
        ("0-49", 3),
        ("none", 1),
    ]
    assert c.buckets[0].rate == round(1 / 11, 4)
    # Nine rows where the LLM said 100; the checks lowered eight of them.
    assert (c.llm_100, c.lowered, c.lowered_rate) == (9, 8, round(8 / 9, 4))
    assert lr.confidence([]).lowered_rate is None


def test_feedback_counts_shown_answers_only() -> None:
    rows = [
        row(outcome="answered", feedback=1),
        row(outcome="answered", feedback=-1),
        row(outcome="verified", feedback=-1),
        row(outcome="verified"),
        row(outcome="fallback", feedback=-1),  # can't happen; ignored anyway
    ]
    f = lr.feedback(rows)
    assert (f.shown, f.up, f.down, f.down_rate) == (4, 1, 2, 0.5)
    assert lr.feedback([]).down_rate is None


def test_review_splits_as_is_and_edited() -> None:
    actions = [
        ActionRow(G1, "docs_missing", None, NOW),
        ActionRow(G1, "approved", False, NOW),
        ActionRow(G2, "approved", True, NOW),
        ActionRow(G3, "approved", False, NOW),
        ActionRow(None, "out_of_scope", None, NOW),  # group deleted since
    ]
    r = lr.review(actions)
    assert (r.groups_reviewed, r.approved, r.approved_as_is, r.edited) == (3, 3, 2, 1)
    assert (r.out_of_scope, r.docs_missing, r.as_is_rate) == (1, 1, round(2 / 3, 4))
    assert lr.review([]).as_is_rate is None


def test_top_asked_counts_the_period() -> None:
    rows = [row(group=G1), row(group=G2), row(group=G2), row(group=G3), row(group=None)]
    assert lr.asked_groups(rows) == [G2, G1, G3]
    groups = [grp(G1, "One?", 50), grp(G2, "Two?", 2, "approved"), grp(G3, "Three?", 9)]
    top = lr.top_asked(rows, groups)
    assert [(t.question, t.asked, t.ask_count, t.review_status) for t in top] == [
        ("Two?", 2, 2, "approved"),
        ("One?", 1, 50, "needs_review"),  # ties: more asked in total first
        ("Three?", 1, 9, "needs_review"),
    ]


def test_top_lists_stop_at_ten() -> None:
    ids = [uuid.UUID(int=i) for i in range(1, 13)]
    rows = [row(group=g) for g in ids]
    groups = [grp(g, f"Q{i}?", i) for i, g in enumerate(ids, 1)]
    assert len(lr.top_asked(rows, groups)) == 10
    unanswered = lr.top_unanswered(groups)
    assert len(unanswered) == 10
    assert (unanswered[0].question, unanswered[0].asked) == ("Q1?", 1)


def test_freshness_lists_stale_datasets_oldest_first() -> None:
    datasets = [
        dataset("fresh", NOW - timedelta(days=13)),
        dataset("old", NOW - timedelta(days=30)),
        dataset("older", NOW - timedelta(days=40)),
        # A sheet synced recently is current even if no value changed.
        dataset("synced", NOW - timedelta(days=60), synced=NOW - timedelta(days=1)),
    ]
    f = lr.freshness(datasets, FreshnessCounts(2, 3), NOW, 14)
    assert [(s.name, s.days_old) for s in f.stale_datasets] == [("older", 40), ("old", 30)]
    assert f.stale_datasets[0].title == "Older"
    assert (f.stale_days, f.stale_group_answers, f.verified_to_recheck) == (14, 2, 3)


@pytest.mark.parametrize(
    ("values", "p50", "p95"),
    [
        ([], None, None),
        ([7], 7, 7),
        ([1, 2, 3, 4], 2, 4),
        (list(range(1, 101)), 50, 95),
        ([300, 100, 200], 200, 300),
    ],
)
def test_percentile_nearest_rank(values: list[int], p50: int | None, p95: int | None) -> None:
    assert (lr.percentile(values, 50), lr.percentile(values, 95)) == (p50, p95)


def test_latency_by_outcome_and_all() -> None:
    rows = [
        row(outcome="fallback", latency=900),
        row(outcome="answered", latency=100),
        row(outcome="answered", latency=300),
        row(outcome="rate_limited", latency=None),
    ]
    assert [(lat.outcome, lat.count, lat.p50_ms, lat.p95_ms) for lat in lr.latency(rows)] == [
        ("answered", 2, 100, 300),
        ("fallback", 1, 900, 900),
        ("rate_limited", 0, None, None),
        ("all", 3, 300, 900),
    ]
    assert [lat.outcome for lat in lr.latency([])] == ["all"]


# --- whole report and export ----------------------------------------------------------------


def sample() -> lr.LiveReport:
    period = lr.day_range(date(2027, 1, 8), date(2027, 1, 9), KTM)
    rows = [
        row(NOW - timedelta(days=1), "answered", final=100, feedback=-1, group=G1),
        row(NOW, "fallback", group=G2, session="s2"),
    ]
    return lr.build(
        period=period,
        rows=rows,
        groups=[grp(G1, "ABC | price?", 4, "approved"), grp(G2, "K2\npermit?", 2)],
        unanswered=[grp(G2, "K2\npermit?", 2)],
        actions=[ActionRow(G1, "approved", True, NOW)],
        datasets=[dataset("trek_prices", NOW - timedelta(days=20))],
        counts=FreshnessCounts(1, 0),
        now=NOW,
        tz=KTM,
        stale_days=14,
    )


def test_build_puts_the_sections_together() -> None:
    report = sample()
    assert (report.timezone, report.generated_at) == ("Asia/Kathmandu", NOW)
    assert report.volume.questions == 2 and report.volume.sessions == 2
    assert report.feedback.down == 1
    assert report.review.edited == 1
    assert [t.group_id for t in report.top_asked] == [G1, G2]
    assert [t.group_id for t in report.top_unanswered] == [G2]
    assert [s.name for s in report.freshness.stale_datasets] == ["trek_prices"]
    assert report.latency[-1].count == 2


def test_markdown() -> None:
    md = lr.render_markdown(sample())
    assert md.startswith("# Live report — 2027-01-08 to 2027-01-09\n")
    assert "Generated 2027-01-09 10:00 (Asia/Kathmandu)" in md
    assert "Questions 2 · Sessions 2" in md
    assert "| 2027-01-08 | 1 |" in md
    assert "| answered | 1 | 50.0% |" in md
    assert "| verified | 0 | 0.0% |" in md
    assert "LLM said 100 on 2; safety checks lowered 1 of them (50.0%)." in md
    assert "\U0001f44e rate 100.0%" in md
    assert "Approved 1 (as-is 0, edited 1; as-is 0.0%)" in md
    assert "| ABC \\| price? | 1 | 4 | approved |" in md  # pipes and newlines escaped
    assert "| K2 permit? | 2 |" in md
    assert "Live data older than 14 days: Trek Prices (trek_prices, 20 days)" in md
    assert "| all | 2 | 100 | 100 |" in md


def test_markdown_when_empty() -> None:
    report = lr.build(
        period=lr.last_questions(50, [], NOW),
        rows=[],
        groups=[],
        unanswered=[],
        actions=[],
        datasets=[],
        counts=FreshnessCounts(0, 0),
        now=NOW,
        tz=KTM,
        stale_days=14,
    )
    md = lr.render_markdown(report)
    assert md.startswith("# Live report — last 50 questions (none yet)\n")
    assert f"| answered | 0 | {lr.NONE} |" in md
    assert "Live data older than 14 days: none" in md
    assert f"| all | 0 | {lr.NONE} | {lr.NONE} |" in md


def test_markdown_of_last_n() -> None:
    rows = [row(NOW - timedelta(days=2)), row(NOW)]
    report = lr.build(
        period=lr.last_questions(500, rows, NOW),
        rows=rows,
        groups=[],
        unanswered=[],
        actions=[],
        datasets=[],
        counts=FreshnessCounts(0, 0),
        now=NOW,
        tz=KTM,
        stale_days=14,
    )
    assert lr.describe(report) == "last 2 questions (since 2027-01-07)"


def test_csv() -> None:
    text = lr.render_csv(sample())
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0] == ["section", "metric", "value"]
    values = {(s, m): v for s, m, v in rows[1:]}
    assert values[("period", "kind")] == "range"
    assert values[("period", "from")] == "2027-01-08"
    assert values[("period", "last_n")] == ""
    assert values[("volume", "questions")] == "2"
    assert values[("volume_per_day", "2027-01-09")] == "1"
    assert values[("outcomes", "answered_rate")] == "0.5"
    assert values[("confidence", "lowered")] == "1"
    assert values[("feedback", "down_rate")] == "1.0"
    assert values[("review", "as_is_rate")] == "0.0"
    assert values[("top_asked", "ABC | price?")] == "1"
    assert values[("top_unanswered", "K2\npermit?")] == "2"  # quoted by the csv writer
    assert values[("freshness_stale_dataset", "trek_prices")] == "20"
    assert values[("latency", "all_p95_ms")] == "100"
