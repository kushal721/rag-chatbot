"""app/ingest/crawl.py: rules and a crawl of a fake site (respx; no network) (#86)."""

from collections.abc import Iterator

import httpx
import pytest
import respx

from app.ingest.crawl import (
    CrawlError,
    CrawlResult,
    crawl,
    is_excluded,
    is_public_address,
    normalize_patterns,
    normalize_site,
    page_url,
    sitemap_urls,
    slug_for,
)

SITE = "https://site.example"


def html(title: str, body: str = "", *, links: tuple[str, ...] = (), head: str = "") -> str:
    anchors = "".join(f'<a href="{href}">{href}</a>' for href in links)
    text = body or f"{title} is a page with enough words to be worth reading by the bot."
    return (
        f"<html><head><title>{title}</title>{head}</head><body>"
        f"<nav>{anchors}</nav><main><h1>{title}</h1><p>{text}</p></main></body></html>"
    )


def page(content: str, status: int = 200, **headers: str) -> httpx.Response:
    return httpx.Response(status, text=content, headers={"content-type": "text/html", **headers})


# --- Rules --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("site.example", "https://site.example/"),
        ("  HTTP://Site.Example:8080/start ", "http://site.example:8080/start"),
        ("https://site.example/a/b", "https://site.example/a/b"),
    ],
)
def test_normalize_site(given: str, expected: str) -> None:
    assert normalize_site(given) == expected


@pytest.mark.parametrize("bad", ["ftp://site.example", "https://", "https://u:p@site.example"])
def test_normalize_site_refuses(bad: str) -> None:
    with pytest.raises(CrawlError):
        normalize_site(bad)


def test_patterns_and_exclusion() -> None:
    patterns = normalize_patterns(
        [" finance ", "", "/account/*", "/finance", "*.pdf", "/blog/202?/*"]
    )
    assert patterns == ["/finance", "/account/*", "*.pdf", "/blog/202?/*"]
    assert is_excluded("/finance", patterns) == "/finance"
    assert is_excluded("/finance/q3", patterns) == "/finance"
    assert is_excluded("/finances", patterns) is None  # a different page
    assert is_excluded("/account/settings/x", patterns) == "/account/*"
    assert is_excluded("/account", patterns) is None
    assert is_excluded("/files/a.pdf", patterns) == "*.pdf"
    assert is_excluded("/blog/2026/hello", patterns) == "/blog/202?/*"
    assert is_excluded("/treks/abc", patterns) is None
    assert is_excluded("/anything", ["/"]) == "/"


def test_page_urls_and_slugs() -> None:
    assert page_url("https://Site.Example/a?b=1#c") == "https://site.example/a"
    assert page_url("https://site.example") == "https://site.example/"
    assert slug_for("/") == "web-home"
    assert slug_for("/treks/abc-trek") == "web-treks-abc-trek"
    assert slug_for("/About_Us.html") == "web-about-us"
    long = slug_for("/" + "very-long-section/" * 10)
    assert len(long) <= 80 and long.startswith("web-very-long")
    assert long != slug_for("/" + "very-long-section/" * 11)


def test_sitemaps() -> None:
    urlset = '<urlset xmlns="x"><url><loc> https://site.example/a </loc></url><url><loc>https://site.example/b</loc></url></urlset>'
    assert sitemap_urls(urlset) == (["https://site.example/a", "https://site.example/b"], [])
    index = "<sitemapindex><sitemap><loc>https://site.example/s1.xml</loc></sitemap></sitemapindex>"
    assert sitemap_urls(index) == ([], ["https://site.example/s1.xml"])
    assert sitemap_urls("not xml") == ([], [])
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]>'
        "<urlset><url><loc>&lol;</loc></url></urlset>"
    )
    assert sitemap_urls(bomb) == ([], [])


def test_public_addresses() -> None:
    assert is_public_address(["93.184.216.34", "2606:2800:220:1::1"])
    for private in ("127.0.0.1", "10.0.0.5", "192.168.1.2", "169.254.169.254", "::1", "fd00::1"):
        assert not is_public_address(["93.184.216.34", private])


# --- Crawl --------------------------------------------------------------------------------


@pytest.fixture
def site() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=SITE, assert_all_called=False) as mock:
        mock.get("/robots.txt").respond(
            text="User-agent: *\nDisallow: /private\nSitemap: https://site.example/map.xml\n"
        )
        mock.get("/map.xml").respond(
            text="<urlset><url><loc>https://site.example/from-sitemap</loc></url>"
            "<url><loc>https://other.example/elsewhere</loc></url></urlset>"
        )
        mock.get("/sitemap.xml").respond(404)
        mock.get("/").mock(
            return_value=page(
                html(
                    "Home",
                    links=(
                        "/treks/abc",
                        "/treks/abc#days",
                        "/finance/report",
                        "/private/x",
                        "/old",
                        "/away",
                        "/js-only",
                        "/secret",
                        "/brochure.pdf",
                        "/missing",
                        "/data",
                        "https://other.example/",
                    ),
                )
            )
        )
        mock.get("/treks/abc").mock(return_value=page(html("ABC trek", links=("/",))))
        mock.get("/from-sitemap").mock(return_value=page(html("From the sitemap")))
        mock.get("/old").mock(return_value=page("", 301, location="/treks/abc"))
        mock.get("/away").mock(return_value=page("", 302, location="https://other.example/x"))
        mock.get("/js-only").mock(
            return_value=page('<html><body><div id="root"></div></body></html>')
        )
        mock.get("/secret").mock(
            return_value=page(html("Secret", head='<meta name="robots" content="noindex">'))
        )
        mock.get("/missing").respond(404)
        mock.get("/data").respond(200, json={"a": 1})
        yield mock


async def run(**kwargs: object) -> CrawlResult:
    async with httpx.AsyncClient() as http:
        options: dict[str, object] = {
            "http": http,
            "max_pages": 50,
            "max_bytes": 1_000_000,
            "allow_private": True,
        }
        options.update(kwargs)
        return await crawl(SITE, ["/finance"], **options)  # type: ignore[arg-type]


async def test_crawls_the_site_by_its_rules(site: respx.MockRouter) -> None:
    result = await run()
    assert [p.path for p in result.pages] == ["/", "/from-sitemap", "/treks/abc"]
    abc = result.pages[2]
    assert (abc.url, abc.title) == ("https://site.example/treks/abc", "ABC trek")
    assert abc.text.startswith("# ABC trek\n\nABC trek is a page")
    assert "/finance/report" not in abc.text  # menus aren't content
    skipped = {s.url.removeprefix(SITE): s.reason for s in result.skipped}
    assert skipped == {
        "/finance/report": "excluded (/finance)",
        "/private/x": "blocked by robots.txt",
        "/js-only": "no text (rendered by JavaScript?)",
        "/secret": "marked noindex",
        "/missing": "HTTP 404",
    }
    assert not result.limit_reached
    called = {c.request.url.path for c in site.calls}
    assert "/brochure.pdf" not in called and "/private/x" not in called
    assert not any(c.request.url.host == "other.example" for c in site.calls)
    assert all(
        c.request.headers["user-agent"].startswith("rag-chatbot-crawler") for c in site.calls
    )


async def test_page_limit(site: respx.MockRouter) -> None:
    result = await run(max_pages=1)
    assert [p.path for p in result.pages] == ["/"]
    assert result.limit_reached
    assert "page limit (1) reached" in {s.reason for s in result.skipped}


async def test_refuses_private_addresses_unless_allowed() -> None:
    async def local(host: str) -> list[str]:
        return ["127.0.0.1"]

    async def missing(host: str) -> list[str]:
        raise OSError("no such host")

    async with httpx.AsyncClient() as http:
        with pytest.raises(CrawlError, match="private address"):
            await crawl(SITE, [], http=http, max_pages=5, max_bytes=1000, resolver=local)
        with pytest.raises(CrawlError, match="Can't find"):
            await crawl(SITE, [], http=http, max_pages=5, max_bytes=1000, resolver=missing)


async def test_unreachable_robots_and_big_pages(site: respx.MockRouter) -> None:
    site.get("/robots.txt").mock(side_effect=httpx.ConnectError("down"))
    result = await run(max_bytes=200)
    assert result.pages == []
    assert [(s.url, s.reason) for s in result.skipped] == [(f"{SITE}/", "page too large")]
    assert "/private/x" not in {c.request.url.path for c in site.calls}  # no links followed
