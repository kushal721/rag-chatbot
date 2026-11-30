"""SystemClock returns timezone-aware UTC (AGENTS.md rule 11)."""

from datetime import UTC, timedelta

from app.clock import SystemClock


def test_system_clock_is_aware_utc() -> None:
    now = SystemClock().now()
    assert now.tzinfo is not None and now.utcoffset() == timedelta(0)
    assert now.tzinfo == UTC
