"""Entity guard (app/pipeline/entities.py, ADR-0008)."""

from pathlib import Path

import pytest

from app.business import load_business_config
from app.pipeline.entities import compare, extract_entities

ROOT = Path(__file__).resolve().parents[2]
ENTITIES = load_business_config(ROOT / "app" / "business.json").entities


def ents(text: str) -> frozenset[str]:
    return extract_entities(text, ENTITIES)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("How much is the ABC trek?", {"abc"}),
        ("How much is Annapurna Base Camp?", {"abc"}),
        ("annapurna   BASE camp price", {"abc"}),
        ("Do I need the Langtang National Park permit?", {"langtang_np"}),
        ("Langtang valley or Langtang National Park?", {"langtang", "langtang_np"}),
        ("ABC or EBC?", {"abc", "ebc"}),
        ("Do I need travel insurance?", set()),
        ("Is the abcd route open?", set()),  # whole words only
        ("Do you run Mustang treks?", set()),  # unknown names aren't entities
        ("Poon Hill, Ghorepani — same thing?", {"poon_hill"}),
    ],
)
def test_extract_entities(text: str, expected: set[str]) -> None:
    assert ents(text) == expected


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("ABC price?", "How much is Annapurna Base Camp?", "same"),
        ("Do I need insurance?", "What gear do I need?", "same"),  # both empty
        ("Do I need insurance for ABC?", "Do I need travel insurance?", "subset"),
        ("Do I need travel insurance?", "Do I need insurance for ABC?", "subset"),
        ("ABC price?", "EBC price?", "conflict"),
        ("ABC or EBC?", "ABC?", "conflict"),
        ("ABC or EBC?", "EBC or ABC?", "same"),
    ],
)
def test_compare(a: str, b: str, expected: str) -> None:
    assert compare(ents(a), ents(b)) == expected
