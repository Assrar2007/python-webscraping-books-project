"""Scrape orchestration: listing pages, optional detail pages, progress events.

Two modes:

* ``listing`` — one request per listing page (20 books each). Fast, but the
  source's listing markup carries no UPC or category, so records are keyed by
  product URL slug instead.
* ``detail``  — additionally requests each product page, which is the only
  place the source exposes UPC, category, stock count, review count, the
  tax breakdown and the description. One request per book, so it is slower.

A failure on one page never discards the records already collected: failures
are accumulated and reported alongside the data.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Iterable

from .config import BOOKS_PER_PAGE, CATALOGUE_URL, TOTAL_LISTING_PAGES
from .fetcher import Fetcher, FetchError
from .models import PageFailure, ParseError, ScrapeProgress, ScrapeResult, utcnow
from .parsing import parse_detail_page, parse_listing_page

ProgressCallback = Callable[[ScrapeProgress], None]

_SLUG_RE = re.compile(r"/catalogue/([^/]+)/index\.html$")


def listing_url(page: int) -> str:
    return f"{CATALOGUE_URL}page-{page}.html"


def slug_for(product_url: str | None) -> str | None:
    """The catalog's primary key: the product URL slug.

    Available from both listing and detail pages, which is what keeps the two
    refresh modes writing to the same row.
    """
    if not product_url:
        return None
    match = _SLUG_RE.search(product_url)
    return match.group(1) if match else product_url


def scrape(
    pages: int = 5,
    *,
    with_details: bool = True,
    fetcher: Fetcher | None = None,
    on_progress: ProgressCallback | None = None,
    detail_limit: int | None = None,
) -> ScrapeResult:
    """Run one scrape and return every record collected plus every failure."""
    pages = max(1, min(int(pages), TOTAL_LISTING_PAGES))
    run_id = uuid.uuid4().hex[:12]
    result = ScrapeResult(
        run_id=run_id,
        started_at=utcnow(),
        pages_requested=pages,
        mode="detail" if with_details else "listing",
    )
    owns_fetcher = fetcher is None
    fetcher = fetcher or Fetcher()
    timestamp = result.started_at

    total_steps = pages + (pages * BOOKS_PER_PAGE if with_details else 0)
    done = 0

    def emit(message: str) -> None:
        if on_progress is not None:
            on_progress(ScrapeProgress(completed=done, total=total_steps, message=message))

    try:
        summaries: list[dict] = []
        for page in range(1, pages + 1):
            url = listing_url(page)
            emit(f"Fetching listing page {page} of {pages}")
            try:
                html = fetcher.get_html(url)
                page_books = parse_listing_page(html, url)
            except (FetchError, ParseError) as exc:
                result.failures.append(PageFailure(url, "listing", str(exc)))
            else:
                result.pages_ok += 1
                summaries.extend(page_books)
            done += 1
            emit(f"Listing page {page} of {pages} done")

        for record in summaries:
            record.setdefault("upc", None)
            record["slug"] = slug_for(record.get("product_url"))
            record["scraped_at"] = timestamp
            record["run_id"] = run_id

        if not with_details:
            result.records = summaries
            return result

        targets = summaries if detail_limit is None else summaries[:detail_limit]
        for index, record in enumerate(targets, start=1):
            url = record.get("product_url")
            emit(f"Fetching book {index} of {len(targets)}")
            if not url:
                result.failures.append(
                    PageFailure("<missing>", "detail", "No product URL on listing")
                )
            else:
                try:
                    detail = parse_detail_page(fetcher.get_html(url), url)
                except (FetchError, ParseError) as exc:
                    result.failures.append(PageFailure(url, "detail", str(exc)))
                else:
                    record.update({k: v for k, v in detail.items() if v is not None})
                    record["source_url"] = record.get("source_url") or url
            done += 1

        result.records = summaries
        return result
    finally:
        result.finished_at = utcnow()
        emit("Finished")
        if owns_fetcher:
            fetcher.close()


def failures_by_stage(failures: Iterable[PageFailure]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for failure in failures:
        counts[failure.stage] = counts.get(failure.stage, 0) + 1
    return counts
