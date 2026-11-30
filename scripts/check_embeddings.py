"""Check the Gemini embeddings setup with a real API call (uses GEMINI_API_KEY from .env).

Usage: python scripts/check_embeddings.py

Embeds three short texts and prints the dimension and similarities. Never run in CI.
"""

import asyncio
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run as a plain script

from app.config import Settings
from app.embeddings import EmbeddingError, create_embedder

TEXTS = [
    "How high is Annapurna Base Camp?",
    "What is the altitude of ABC?",
    "What is your refund policy?",
]


async def run(settings: Settings | None = None) -> int:
    settings = settings or Settings()
    if settings.gemini_api_key is None:
        print("GEMINI_API_KEY is not set (add it to .env).", file=sys.stderr)
        return 2
    async with httpx.AsyncClient(timeout=30.0) as http:
        embedder = create_embedder(settings, http)
        try:
            same, paraphrase, other = await embedder.embed(TEXTS, "query")
        except EmbeddingError as exc:
            print(f"Embeddings call failed: {exc}", file=sys.stderr)
            return 1

    def sim(a: list[float], b: list[float]) -> float:
        return sum(x * y for x, y in zip(a, b, strict=True))

    print(f"OK: model {settings.embedding_model}, {len(same)} dimensions")
    print(f"  paraphrase similarity: {sim(same, paraphrase):.3f}  ({TEXTS[0]!r} vs {TEXTS[1]!r})")
    print(f"  unrelated similarity:  {sim(same, other):.3f}  ({TEXTS[0]!r} vs {TEXTS[2]!r})")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
