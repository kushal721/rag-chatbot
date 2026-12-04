"""Read a website page by page for the bot (#86).

Starts at the site address and its sitemaps, follows links on the same host, obeys robots.txt,
skips `noindex` pages and the paths the owner excluded. Plain HTTP only: a site that renders
its text with JavaScript must be server-rendered or prerendered.

Safety: http(s) only, one host, redirects only within it, and no private, loopback or
link-local addresses unless the server allows them (local development).
"""

import asyncio
import hashlib
import ipaddress
import logging
import re
import socket
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from urllib.parse import urldefrag, urljoin, urlsplit
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree

import httpx

from app.ingest.html import ExtractedPage, extract_page

logger = logging.getLogger(__name__)

USER_AGENT = "rag-chatbot-crawler/1.0"
FETCH_TIMEOUT = 15.0
MIN_TEXT_CHARS = 40
MAX_SITEMAPS = 10
SKIP_EXTENSIONS = re.compile(
    r"\.(pdf|jpe?g|png|gif|webp|svg|ico|css|js|json|xml|zip|gz|mp4|mp3|woff2?|ttf)$", re.I
)


class CrawlError(Exception):
    """The crawl can't start (bad address, unreachable or refused host); shown to the admin."""


@dataclass(frozen=True)
class CrawledPage:
    url: str
    path: str
    title: str
    text: str
    html_bytes: int


@dataclass(frozen=True)
class Skipped:
    url: str
    reason: str


@dataclass
class CrawlResult:
    pages: list[CrawledPage] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    limit_reached: bool = False


# --- Rules (pure) -------------------------------------------------------------------------


def normalize_site(address: str) -> str:
    """`example.com/x` → `https://example.com/x`; refuses anything but http(s) with a host."""
    address = address.strip()
    if "://" not in address:
        address = "https://" + address
    parts = urlsplit(address)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise CrawlError("Enter a web address starting with http:// or https://.")
    if parts.username or parts.password:
        raise CrawlError("The address can't contain a user name or password.")
    path = parts.path or "/"
    return f"{parts.scheme}://{parts.netloc.lower()}{path}"


def normalize_patterns(lines: Iterable[str]) -> list[str]:
    """Excluded paths, one per line: trimmed, each starting with `/`, no duplicates."""
    out: list[str] = []
    for line in lines:
        p = line.strip()
        if not p:
            continue
        if not p.startswith("/") and not p.startswith("*"):
            p = "/" + p
        if p not in out:
            out.append(p)
    return out


def is_excluded(path: str, patterns: Sequence[str]) -> str | None:
    """The pattern that excludes `path`, or None. `/finance` also covers `/finance/...`;
    `*` matches anything, including `/`."""
    path = path or "/"
    for pattern in patterns:
        if any(ch in pattern for ch in "*?["):
            if fnmatchcase(path, pattern):
                return pattern
            continue
        base = pattern.rstrip("/") or "/"
        if path == base or path.startswith(base.rstrip("/") + "/") or base == "/":
            return pattern
    return None


def page_url(url: str) -> str:
    """The URL a page is known by: no fragment, no query (avoids endless filtered views)."""
    parts = urlsplit(urldefrag(url)[0])
    return f"{parts.scheme}://{parts.netloc.lower()}{parts.path or '/'}"


def slug_for(path: str) -> str:
    """A document slug for a page path: `/` → `web-home`, `/treks/abc` → `web-treks-abc`."""
    words = re.sub(r"[^a-z0-9]+", "-", path.lower()).strip("-")
    words = re.sub(r"-(html?|php|aspx?)$", "", words)
    slug = f"web-{words or 'home'}"
    if len(slug) > 80:
        digest = hashlib.sha256(path.encode()).hexdigest()[:8]
        slug = f"{slug[:71].rstrip('-')}-{digest}"
    return slug


def sitemap_urls(xml: str) -> tuple[list[str], list[str]]:
    """(page URLs, nested sitemap URLs) from a sitemap or sitemap index; empty if not XML.

    Sitemaps never need a DOCTYPE, so one (and with it any entity tricks) is refused unread."""
    if "<!doctype" in xml.lower() or "<!entity" in xml.lower() or len(xml) > 5_000_000:
        return [], []
    try:
        root = ElementTree.fromstring(xml)  # noqa: S314 - no DOCTYPE/entities (checked above)
    except ElementTree.ParseError:
        return [], []
    locs = [el.text.strip() for el in root.iter() if el.tag.endswith("loc") and el.text]
    if root.tag.endswith("sitemapindex"):
        return [], locs
    return locs, []


def is_public_address(addresses: Iterable[str]) -> bool:
    """False if any address the host resolves to is private, loopback, link-local or reserved."""
    for a in addresses:
        ip = ipaddress.ip_address(a)
        if not ip.is_global or ip.is_multicast:
            return False
    return True


# --- Crawl --------------------------------------------------------------------------------

Resolver = Callable[[str], Awaitable[list[str]]]


async def resolve(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


@dataclass
class _Site:
    origin: str  # scheme://host[:port]
    host: str
    robots: RobotFileParser


async def crawl(
    address: str,
    excluded: Sequence[str],
    *,
    http: httpx.AsyncClient,
    max_pages: int,
    max_bytes: int,
    allow_private: bool = False,
    resolver: Resolver | None = None,
) -> CrawlResult:
    """Every readable page of the site at `address`, at most `max_pages`."""
    start = normalize_site(address)
    parts = urlsplit(start)
    host = parts.hostname or ""
    if not allow_private:
        try:
            addresses = await (resolver or resolve)(host)
        except OSError as exc:
            raise CrawlError(f"Can't find {host}.") from exc
        if not addresses or not is_public_address(addresses):
            raise CrawlError(f"{host} is a private address; the crawler only reads public sites.")
    site = _Site(f"{parts.scheme}://{parts.netloc.lower()}", host, RobotFileParser())

    async def get(url: str) -> httpx.Response:
        return await http.get(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
            timeout=FETCH_TIMEOUT,
            follow_redirects=False,
        )

    # robots.txt (missing = everything allowed)
    robots_lines: list[str] = []
    try:
        r = await get(site.origin + "/robots.txt")
        if r.status_code == 200:
            robots_lines = r.text.splitlines()
    except httpx.HTTPError:
        pass
    site.robots.parse(robots_lines)

    # Queue: the start page, then the sitemaps' pages, then links as they are found.
    queue: list[str] = [page_url(start)]
    seen: set[str] = set(queue)
    result = CrawlResult()

    def enqueue(url: str) -> None:
        u = page_url(url)
        if u in seen or urlsplit(u).netloc.lower() != urlsplit(site.origin).netloc:
            return
        seen.add(u)
        queue.append(u)

    sitemaps = [*(site.robots.site_maps() or []), site.origin + "/sitemap.xml"]
    done_maps: set[str] = set()
    while sitemaps and len(done_maps) < MAX_SITEMAPS:
        sm = sitemaps.pop(0)
        if sm in done_maps or urlsplit(sm).netloc.lower() != urlsplit(site.origin).netloc:
            continue
        done_maps.add(sm)
        try:
            r = await get(sm)
        except httpx.HTTPError:
            continue
        if r.status_code != 200:
            continue
        pages, nested = sitemap_urls(r.text)
        for p in pages:
            enqueue(p)
        sitemaps.extend(nested)

    while queue:
        url = queue.pop(0)
        path = urlsplit(url).path or "/"
        rule = is_excluded(path, excluded)
        if rule:
            result.skipped.append(Skipped(url, f"excluded ({rule})"))
            continue
        if SKIP_EXTENSIONS.search(path):
            continue
        if not site.robots.can_fetch(USER_AGENT, url):
            result.skipped.append(Skipped(url, "blocked by robots.txt"))
            continue
        if len(result.pages) >= max_pages:
            result.limit_reached = True
            result.skipped.append(Skipped(url, f"page limit ({max_pages}) reached"))
            continue
        try:
            r = await get(url)
        except httpx.HTTPError as exc:
            result.skipped.append(Skipped(url, f"couldn't load ({type(exc).__name__})"))
            continue
        if r.is_redirect:
            target = r.headers.get("location")
            if target:
                enqueue(urljoin(url, target))
            continue
        if r.status_code != 200:
            result.skipped.append(Skipped(url, f"HTTP {r.status_code}"))
            continue
        kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if kind not in {"text/html", "application/xhtml+xml"}:
            continue
        if len(r.content) > max_bytes:
            result.skipped.append(Skipped(url, "page too large"))
            continue
        page: ExtractedPage = extract_page(r.text, url)
        for link in page.links:
            enqueue(link)
        if page.noindex:
            result.skipped.append(Skipped(url, "marked noindex"))
            continue
        if len(page.text) < MIN_TEXT_CHARS:
            result.skipped.append(Skipped(url, "no text (rendered by JavaScript?)"))
            continue
        result.pages.append(CrawledPage(url, path, page.title, page.text, len(r.content)))
    logger.info(
        "crawl finished",
        extra={
            "host": host,
            "pages": len(result.pages),
            "skipped": len(result.skipped),
            "limit_reached": result.limit_reached,
        },
    )
    return result
