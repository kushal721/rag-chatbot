"""Test doubles (docs/testing.md section 1).

`FakeRepo` is an in-memory implementation of every repo protocol; each area is added
alongside its Postgres implementation. FakeLLM and FakeSheets arrive with the modules they
stand in for.
"""

import copy
import hashlib
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.embeddings import EmbeddingTask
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


class FakeEmbedder:
    """Deterministic embeddings: a hashed bag of words, unit length.

    Texts sharing words get a higher cosine similarity, so retrieval and grouping tests
    behave sensibly; the same text always gives the same vector. Task is ignored.
    """

    def __init__(self, dim: int = 768) -> None:
        self.dim = dim
        self.calls: list[tuple[list[str], EmbeddingTask]] = []

    async def embed(self, texts: Sequence[str], task: EmbeddingTask) -> list[list[float]]:
        if any(not t.strip() for t in texts):
            raise ValueError("cannot embed blank text")
        self.calls.append((list(texts), task))
        return [self.vector(text) for text in texts]

    def vector(self, text: str) -> list[float]:
        values = [0.0] * self.dim
        for token in re.findall(r"[a-z0-9]+", text.lower()) or ["<none>"]:
            digest = hashlib.sha256(token.encode()).digest()
            index = int.from_bytes(digest[:4], "big") % self.dim
            values[index] += 1.0 if digest[4] & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in values))
        return [v / norm for v in values]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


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
