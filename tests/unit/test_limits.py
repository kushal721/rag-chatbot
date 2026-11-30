"""Daily question limits (app/pipeline/limits.py) with a fixed clock and fake log."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.pipeline.limits import LimitDecision, check_limits, day_start
from tests.fakes import KATHMANDU, FakeLogRow, FakeQuestionLogRepo, FixedClock

TZ = ZoneInfo("Asia/Kathmandu")
NOW = datetime(2027, 1, 9, 10, 0, tzinfo=KATHMANDU)


def log_with(*rows: FakeLogRow) -> FakeQuestionLogRepo:
    log = FakeQuestionLogRepo()
    for row in rows:
        log.add(row)
    return log


def asked(n: int, *, session: str = "s1", client: str | None = "c1", at: datetime = NOW,
          outcome: str = "answered") -> list[FakeLogRow]:  # fmt: skip
    return [FakeLogRow(at - timedelta(minutes=i + 1), outcome, session, client) for i in range(n)]


async def check(log: FakeQuestionLogRepo, *, session: str = "s1", client: str | None = "c1",
                clock: FixedClock | None = None) -> LimitDecision:  # fmt: skip
    return await check_limits(
        log, clock or FixedClock(NOW), tz=TZ, session_id=session, client_hash=client,
        max_per_session=3, max_per_client=5,
    )  # fmt: skip


# --- day_start ----------------------------------------------------------------------------


def test_day_start_is_kathmandu_midnight_in_utc() -> None:
    # 2027-01-09 00:00 +05:45 == 2027-01-08 18:15 UTC
    assert day_start(NOW, TZ) == datetime(2027, 1, 8, 18, 15, tzinfo=UTC)


def test_day_start_from_utc_input_near_midnight() -> None:
    # 18:20 UTC is already 00:05 the next day in Kathmandu
    assert day_start(datetime(2027, 1, 8, 18, 20, tzinfo=UTC), TZ) == datetime(
        2027, 1, 8, 18, 15, tzinfo=UTC
    )


def test_day_start_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError, match="naive"):
        day_start(datetime(2027, 1, 9, 10, 0), TZ)  # noqa: DTZ001 - testing the guard


# --- check_limits -------------------------------------------------------------------------


async def test_allowed_under_limits() -> None:
    assert await check(log_with(*asked(2))) == LimitDecision(allowed=True)


async def test_session_limit_reached() -> None:
    decision = await check(log_with(*asked(3)))
    assert decision == LimitDecision(allowed=False, exceeded="session")


async def test_client_limit_across_many_sessions() -> None:
    rows = [row for i in range(5) for row in asked(1, session=f"s{i + 10}")]
    decision = await check(log_with(*rows), session="fresh-session")
    assert decision == LimitDecision(allowed=False, exceeded="client")


async def test_other_clients_do_not_count() -> None:
    rows = [row for i in range(5) for row in asked(1, session=f"s{i + 10}", client="other")]
    assert (await check(log_with(*rows), session="fresh-session")).allowed


async def test_rate_limited_rows_do_not_count() -> None:
    log = log_with(*asked(2), *asked(10, outcome="rate_limited"))
    assert (await check(log)).allowed


async def test_yesterday_in_kathmandu_does_not_count() -> None:
    clock = FixedClock(datetime(2027, 1, 9, 0, 5, tzinfo=KATHMANDU))
    midnight = datetime(2027, 1, 9, 0, 0, tzinfo=KATHMANDU)
    log = log_with(*asked(3, at=midnight))  # 23:57-23:59 on the 8th: the session limit
    assert (await check(log, clock=clock)).allowed
    for row in asked(3, at=clock.now()):  # 00:02-00:04 on the 9th
        log.add(row)
    assert not (await check(log, clock=clock)).allowed


async def test_limit_resets_at_kathmandu_midnight() -> None:
    clock = FixedClock(datetime(2027, 1, 9, 23, 50, tzinfo=KATHMANDU))
    log = log_with(*asked(3, at=clock.now()))
    assert not (await check(log, clock=clock)).allowed
    clock.advance(timedelta(minutes=15))  # 00:05 on the 10th
    assert (await check(log, clock=clock)).allowed


async def test_without_client_hash_only_session_limit_applies() -> None:
    rows = [row for i in range(9) for row in asked(1, session=f"s{i + 10}", client=None)]
    assert (await check(log_with(*rows), session="fresh", client=None)).allowed


async def test_fake_requires_exactly_one_key() -> None:
    with pytest.raises(ValueError, match="exactly one"):
        await FakeQuestionLogRepo().count_questions(since=NOW)


def test_fixed_clock_rejects_naive() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        FixedClock(datetime(2027, 1, 9))  # noqa: DTZ001 - testing the guard
