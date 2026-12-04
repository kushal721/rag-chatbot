"""Injectable clock (AGENTS.md section 5): logic never calls datetime.now() directly."""

from datetime import UTC, datetime
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime:
        """Current time, timezone-aware."""
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class FrozenClock:
    """Always the same moment: the evaluation runs the pipeline at a fixed time, so cases about
    "the next departure" give the same answer every run."""

    def __init__(self, moment: datetime) -> None:
        if moment.tzinfo is None:
            raise ValueError("FrozenClock needs a timezone-aware datetime")
        self._moment = moment

    def now(self) -> datetime:
        return self._moment
