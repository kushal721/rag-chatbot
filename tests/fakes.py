"""Test doubles (docs/testing.md section 1).

`FakeRepo` is an in-memory implementation of every repo protocol; each area is added
alongside its Postgres implementation. FakeLLM, FakeEmbedder and FakeSheets arrive with the
modules they stand in for.
"""

import copy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.repo import Repos
from app.repo.settings import Json

KATHMANDU = timezone(timedelta(hours=5, minutes=45))


class FixedClock:
    """Defaults to 2027-01-09 10:00 in Kathmandu (docs/testing.md)."""

    def __init__(self, now: datetime | None = None) -> None:
        self._now = now or datetime(2027, 1, 9, 10, 0, tzinfo=KATHMANDU)
        if self._now.tzinfo is None:
            raise ValueError("FixedClock needs a timezone-aware datetime")

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> None:
        self._now += delta


class FakeSettingsRepo:
    def __init__(self) -> None:
        self.values: dict[str, Json] = {}

    async def get(self, key: str) -> Json:
        return copy.deepcopy(self.values.get(key))

    async def set(self, key: str, value: Json) -> None:
        self.values[key] = copy.deepcopy(value)


@dataclass(frozen=True)
class FakeLogRow:
    created_at: datetime
    outcome: str = "answered"
    session_id: str | None = None
    client_hash: str | None = None


class FakeQuestionLogRepo:
    def __init__(self) -> None:
        self.rows: list[FakeLogRow] = []

    def add(self, row: FakeLogRow) -> None:
        """Test helper until the real insert arrives in #18."""
        self.rows.append(row)

    async def count_questions(
        self, *, since: datetime, session_id: str | None = None, client_hash: str | None = None
    ) -> int:
        if (session_id is None) == (client_hash is None):
            raise ValueError("give exactly one of session_id or client_hash")
        return sum(
            1
            for r in self.rows
            if r.created_at >= since
            and r.outcome != "rate_limited"
            and (r.session_id == session_id if session_id is not None else True)
            and (r.client_hash == client_hash if client_hash is not None else True)
        )


@dataclass(frozen=True)
class FakeRepo(Repos):
    settings: FakeSettingsRepo = field(default_factory=FakeSettingsRepo)
    question_log: FakeQuestionLogRepo = field(default_factory=FakeQuestionLogRepo)
