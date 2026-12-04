"""The website as a knowledge source (#86): the owner's settings, and a crawl that stores each
page as a document (`web-…` slug) through the normal ingest path.

A page whose text didn't change keeps its version (no embedding calls); a changed page gets a
new version, which flags linked approved answers for re-check like any document. After a
complete crawl, pages that are gone from the site or now excluded are retired.
"""

import hashlib
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import httpx

from app.clock import Clock
from app.embeddings import Embedder
from app.ingest.crawl import CrawlError, crawl, normalize_patterns, normalize_site, slug_for
from app.ingest.index import IngestError, ingest_document
from app.ingest.parse import FrontMatter
from app.repo.documents import DocumentsRepo
from app.repo.settings import Json, SettingsRepo

logger = logging.getLogger(__name__)

WEBSITE = "website"  # settings key: {"address": str | None, "excluded": [str]}
WEBSITE_CRAWL = "website_crawl"  # settings key: the last crawl's summary
WEB_PREFIX = "web-"


@dataclass(frozen=True)
class WebsiteConfig:
    address: str | None
    excluded: tuple[str, ...]


async def load_config(settings: SettingsRepo) -> WebsiteConfig:
    value = await settings.get(WEBSITE)
    if not isinstance(value, dict):
        return WebsiteConfig(None, ())
    address = value.get("address")
    excluded = value.get("excluded")
    return WebsiteConfig(
        address if isinstance(address, str) else None,
        tuple(str(p) for p in excluded) if isinstance(excluded, list) else (),
    )


async def save_config(
    settings: SettingsRepo, address: str | None, excluded: Sequence[str]
) -> WebsiteConfig:
    """Validates and stores the settings; raises CrawlError for a bad address."""
    config = WebsiteConfig(
        normalize_site(address) if address and address.strip() else None,
        tuple(normalize_patterns(excluded)),
    )
    await settings.set(WEBSITE, {"address": config.address, "excluded": list(config.excluded)})
    return config


async def last_crawl(settings: SettingsRepo) -> Json:
    return await settings.get(WEBSITE_CRAWL)


async def crawl_website(
    *,
    settings: SettingsRepo,
    documents: DocumentsRepo,
    embedder: Embedder,
    http: httpx.AsyncClient,
    clock: Clock,
    today: date,
    max_pages: int,
    max_bytes: int,
    allow_private: bool,
) -> dict[str, Json]:
    """Crawl the configured site, store its pages and save the summary (also returned).

    Raises CrawlError when no site is set or it can't be crawled at all; the summary records
    a failure part-way (pages stored until then stay, nothing is retired).
    """
    config = await load_config(settings)
    if config.address is None:
        raise CrawlError("Set the website address first.")
    started = clock.now()
    summary: dict[str, Json] = {
        "address": config.address,
        "excluded": list(config.excluded),
        "started_at": started.isoformat(),
        "finished_at": None,
        "pages": [],
        "skipped": [],
        "retired": [],
        "limit_reached": False,
        "error": None,
    }
    try:
        result = await crawl(
            config.address,
            config.excluded,
            http=http,
            max_pages=max_pages,
            max_bytes=max_bytes,
            allow_private=allow_private,
        )
    except CrawlError as exc:
        summary["error"] = str(exc)
        summary["finished_at"] = clock.now().isoformat()
        await settings.set(WEBSITE_CRAWL, summary)
        raise
    pages: list[Json] = []
    skipped: list[Json] = [{"url": s.url, "reason": s.reason} for s in result.skipped]
    kept: set[str] = set()
    try:
        for page in result.pages:
            slug = slug_for(page.path)
            if slug in kept:
                continue
            kept.add(slug)
            body = page.text if page.text.startswith("# ") else f"# {page.title}\n\n{page.text}"
            data = body.encode()
            active = await documents.get_active(slug)
            unchanged = (
                active is not None
                and active.content_hash == hashlib.sha256(data).hexdigest()
                and active.title == page.title
            )
            meta = FrontMatter(
                slug=slug,
                title=page.title,
                effective_date=active.effective_date if unchanged and active else today,
            )
            try:
                ingested = await ingest_document(
                    f"{slug}.md",
                    data,
                    documents=documents,
                    embedder=embedder,
                    max_bytes=max_bytes,
                    meta=meta,
                )
            except IngestError as exc:
                skipped.append({"url": page.url, "reason": str(exc)})
                continue
            pages.append(
                {
                    "url": page.url,
                    "slug": slug,
                    "title": page.title,
                    "outcome": ingested.outcome,
                }
            )
        complete = not result.limit_reached
        retired: list[Json] = []
        if complete:
            for row in await documents.list_documents():
                doc = row.document
                if (
                    doc.slug.startswith(WEB_PREFIX)
                    and doc.status == "active"
                    and doc.slug not in kept
                    and await documents.retire(doc.id) is not None
                ):
                    retired.append(doc.slug)
        summary["retired"] = retired
    except Exception as exc:
        # Embeddings or the database failed part-way: keep what was stored, report it.
        logger.exception("website crawl failed", extra={"address": config.address})
        summary["error"] = f"Stopped part-way: {type(exc).__name__}. Pages read so far are kept."
    summary["pages"] = pages
    summary["skipped"] = skipped
    summary["limit_reached"] = result.limit_reached
    summary["finished_at"] = clock.now().isoformat()
    await settings.set(WEBSITE_CRAWL, summary)
    logger.info(
        "website crawled",
        extra={
            "pages": len(pages),
            "skipped": len(skipped),
            "retired": len(summary["retired"]) if isinstance(summary["retired"], list) else 0,
        },
    )
    return summary
