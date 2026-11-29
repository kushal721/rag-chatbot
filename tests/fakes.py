"""Test doubles (docs/testing.md section 1).

`FakeRepo` is an in-memory implementation of every repo protocol; each area is added
alongside its Postgres implementation. FakeLLM, FakeEmbedder, FixedClock and FakeSheets
arrive with the modules they stand in for.
"""

import copy
from dataclasses import dataclass, field

from app.repo import Repos
from app.repo.settings import Json


class FakeSettingsRepo:
    def __init__(self) -> None:
        self.values: dict[str, Json] = {}

    async def get(self, key: str) -> Json:
        return copy.deepcopy(self.values.get(key))

    async def set(self, key: str, value: Json) -> None:
        self.values[key] = copy.deepcopy(value)


@dataclass(frozen=True)
class FakeRepo(Repos):
    settings: FakeSettingsRepo = field(default_factory=FakeSettingsRepo)
