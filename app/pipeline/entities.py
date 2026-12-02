"""Entity extraction and the same/subset/conflict guard (pure, ADR-0008).

Questions that differ only in the trek, permit or offer they name embed almost identically, so
similarity alone would return or group the wrong answer. `compare` tells whether two questions
are about the same things (answer-pipeline.md section 9). The guard can only prevent a match.
"""

import re
from collections.abc import Mapping, Sequence
from typing import Literal

from app.business import normalise

Comparison = Literal["same", "subset", "conflict"]


def extract_entities(text: str, entities: Mapping[str, Sequence[str]]) -> frozenset[str]:
    """Canonical keys of the entities `text` names: aliases matched case-insensitively on whole
    words after normalisation; where aliases overlap, the longest wins."""
    folded = normalise(text)
    aliases = sorted(
        ((normalise(alias), key) for key, names in entities.items() for alias in names),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
    taken: list[tuple[int, int]] = []
    found: set[str] = set()
    for alias, key in aliases:
        for m in re.finditer(rf"(?<!\w){re.escape(alias)}(?!\w)", folded):
            if any(m.start() < end and start < m.end() for start, end in taken):
                continue
            taken.append((m.start(), m.end()))
            found.add(key)
    return frozenset(found)


def compare(a: frozenset[str], b: frozenset[str]) -> Comparison:
    """`same` when equal (including both empty), `subset` when exactly one side names none,
    otherwise `conflict`."""
    if a == b:
        return "same"
    if not a or not b:
        return "subset"
    return "conflict"
