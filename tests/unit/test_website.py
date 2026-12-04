"""app/ingest/website.py: settings and a crawl stored as documents (#86)."""

from collections.abc import Iterator, Sequence
from datetime import date
from typing import Any

import httpx
import pytest
import respx

from app.embeddings import EmbeddingError, EmbeddingTask
from app.ingest import crawl as crawl_module
from app.ingest import website
from app.ingest.crawl import CrawlError
from app.ingest.index import ingest_document
from app.ingest.parse import FrontMatter
from tests.fakes import FakeEmbedder, FakeRepo, FixedClock

SITE = "https://site.example"
TODAY = date(2027, 1, 9)


def html(title: str, text: str, links: Sequence[str] = ()) -> str:
    anchors = "".join(f'<a href="{href}">x</a>' for href in links)
    return (
        f"<html><head><title>{title}</title></head><body><nav>{anchors}</nav>"
        f"<main><h1>{title}</h1><p>{text}</p></main></body></html>"
    )


PAGES = {
    "/": html("Home", "We run guided treks in Nepal from Kathmandu.", ["/treks/abc", "/faq"]),
    "/treks/abc": html("ABC trek", "Ten days to Annapurna Base Camp at 4,130 m."),
    "/faq": html("FAQ", "Answers to the questions we hear most often."),
}


@pytest.fixture
def pages() -> dict[str, str]:
    return dict(PAGES)


@pytest.fixture
def site(pages: dict[str, str]) -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=SITE, assert_all_called=False) as mock:
        mock.get("/robots.txt").respond(404)
        mock.get("/sitemap.xml").respond(404)

        def serve(request: httpx.Request) -> httpx.Response:
            body = pages.get(request.url.path)
            if body is None:
                return httpx.Response(404)
            return httpx.Response(200, text=body, headers={"content-type": "text/html"})

        mock.get(url__regex=r"^https://site\.example/(?!robots\.txt|sitemap\.xml).*").mock(
            side_effect=serve
        )
        yield mock


class FailingEmbedder(FakeEmbedder):
    async def embed(self, texts: Sequence[str], task: EmbeddingTask) -> list[list[float]]:
        raise EmbeddingError("quota")


async def run(repos: FakeRepo, embedder: FakeEmbedder, **kwargs: Any) -> dict[str, Any]:
    async with httpx.AsyncClient() as http:
        options: dict[str, Any] = {
            "settings": repos.settings,
            "documents": repos.documents,
            "embedder": embedder,
            "http": http,
            "clock": FixedClock(),
            "today": TODAY,
            "max_pages": 50,
            "max_bytes": 1_000_000,
            "allow_private": True,
        }
        options.update(kwargs)
        return await website.crawl_website(**options)


async def active_slugs(repos: FakeRepo) -> dict[str, int]:
    return {
        r.document.slug: r.document.version
        for r in await repos.documents.list_documents()
        if r.document.status == "active"
    }


async def test_settings() -> None:
    repos = FakeRepo()
    assert await website.load_config(repos.settings) == website.WebsiteConfig(None, ())
    saved = await website.save_config(repos.settings, " site.example ", ["finance", " ", "/x/*"])
    assert saved == website.WebsiteConfig("https://site.example/", ("/finance", "/x/*"))
    assert await website.load_config(repos.settings) == saved
    with pytest.raises(CrawlError):
        await website.save_config(repos.settings, "ftp://site.example", [])
    assert await website.save_config(repos.settings, "  ", []) == website.WebsiteConfig(None, ())


async def test_needs_an_address() -> None:
    with pytest.raises(CrawlError, match="address first"):
        await run(FakeRepo(), FakeEmbedder())


async def test_crawl_stores_pages_then_keeps_unchanged_ones(site: respx.MockRouter) -> None:
    repos = FakeRepo()
    embedder = FakeEmbedder()
    await website.save_config(repos.settings, SITE, ["/faq"])

    summary = await run(repos, embedder)
    assert summary["pages"] == [
        {"url": f"{SITE}/", "slug": "web-home", "title": "Home", "outcome": "created"},
        {
            "url": f"{SITE}/treks/abc",
            "slug": "web-treks-abc",
            "title": "ABC trek",
            "outcome": "created",
        },
    ]
    assert summary["skipped"] == [{"url": f"{SITE}/faq", "reason": "excluded (/faq)"}]
    assert (summary["error"], summary["retired"], summary["limit_reached"]) == (None, [], False)
    assert summary["finished_at"] == FixedClock().now().isoformat()
    assert await website.last_crawl(repos.settings) == summary
    doc = await repos.documents.get_active("web-treks-abc")
    assert doc is not None and (doc.title, doc.effective_date) == ("ABC trek", TODAY)
    assert doc.filename == "web-treks-abc.md"

    calls = len(embedder.calls)
    again = await run(repos, embedder, today=date(2027, 1, 10))
    assert [p["outcome"] for p in again["pages"]] == ["unchanged", "unchanged"]
    assert len(embedder.calls) == calls  # nothing re-embedded
    still = await repos.documents.get_active("web-treks-abc")
    assert still is not None and still.effective_date == TODAY


async def test_changed_pages_get_a_version_and_gone_pages_are_retired(
    site: respx.MockRouter, pages: dict[str, str]
) -> None:
    repos = FakeRepo()
    await website.save_config(repos.settings, SITE, [])
    # A document the owner uploaded is never touched by the crawler.
    await ingest_document(
        "policy.md",
        b"# Policy\n\nCancel up to 30 days before.",
        documents=repos.documents,
        embedder=FakeEmbedder(),
        max_bytes=10_000,
        meta=FrontMatter(slug="booking-policy", title="Policy", effective_date=TODAY),
    )
    await run(repos, FakeEmbedder())
    assert await active_slugs(repos) == {
        "booking-policy": 1,
        "web-home": 1,
        "web-treks-abc": 1,
        "web-faq": 1,
    }

    pages["/treks/abc"] = html("ABC trek", "Eleven days now, with a rest day in Chhomrong.")
    pages["/"] = html("Home", "We run guided treks in Nepal from Kathmandu.", ["/treks/abc"])
    summary = await run(repos, FakeEmbedder(), today=date(2027, 2, 1))
    assert {p["slug"]: p["outcome"] for p in summary["pages"]} == {
        "web-home": "unchanged",  # only its menu changed, and menus aren't content
        "web-treks-abc": "updated",
    }
    assert summary["retired"] == ["web-faq"]
    slugs = await active_slugs(repos)
    assert slugs["web-treks-abc"] == 2 and "web-faq" not in slugs
    assert slugs["booking-policy"] == 1


async def test_limit_reached_retires_nothing(site: respx.MockRouter) -> None:
    repos = FakeRepo()
    await website.save_config(repos.settings, SITE, [])
    await run(repos, FakeEmbedder())
    summary = await run(repos, FakeEmbedder(), max_pages=1)
    assert summary["limit_reached"] is True
    assert summary["retired"] == []
    assert set(await active_slugs(repos)) == {"web-home", "web-treks-abc", "web-faq"}


async def test_a_failure_part_way_is_saved_and_retires_nothing(site: respx.MockRouter) -> None:
    repos = FakeRepo()
    await website.save_config(repos.settings, SITE, [])
    summary = await run(repos, FailingEmbedder())
    assert summary["error"] == "Stopped part-way: EmbeddingError. Pages read so far are kept."
    assert summary["pages"] == [] and summary["retired"] == []
    assert await website.last_crawl(repos.settings) == summary


async def test_a_refused_site_is_saved_and_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    repos = FakeRepo()
    await website.save_config(repos.settings, SITE, [])

    async def private(host: str) -> list[str]:
        return ["10.0.0.1"]

    monkeypatch.setattr(crawl_module, "resolve", private)  # no real DNS in unit tests
    with pytest.raises(CrawlError, match="private address"):
        await run(repos, FakeEmbedder(), allow_private=False)
    saved = await website.last_crawl(repos.settings)
    assert isinstance(saved, dict)
    assert (
        saved["error"] == "site.example is a private address; the crawler only reads public sites."
    )
    assert saved["pages"] == []
