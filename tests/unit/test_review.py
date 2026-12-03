"""Pure helpers of the review actions (app/pipeline/review.py)."""

from app.pipeline.review import live_checks, strip_citations


def test_strip_citations() -> None:
    assert strip_citations("Ten days [D1]. Permits [D2][L1] included [V1].") == (
        "Ten days. Permits included."
    )
    assert strip_citations("  No markers, [D] or [X1].  ") == "No markers, [D] or [X1]."


def test_live_checks_one_per_fact() -> None:
    template = (
        "{trek_prices.price_usd:abc|usd} ({trek_prices.price_usd:abc}),"
        " {offers.discount_percent:group4|percent}"
    )
    assert live_checks(template) == [
        {"dataset": "trek_prices", "key": "abc", "field": "price_usd"},
        {"dataset": "offers", "key": "group4", "field": "discount_percent"},
    ]
    assert live_checks("No placeholders.") == []
