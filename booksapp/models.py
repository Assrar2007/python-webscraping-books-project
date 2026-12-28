"""Schema definitions and result containers shared across the pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

#: Canonical column order of the catalog table.
#:
#: ``slug`` is the primary key, not ``upc``. The UPC only exists on product
#: detail pages, so a listing-only refresh has none — keying on the product
#: URL slug, which both modes always have, is what lets a fast listing refresh
#: update a book that a detail refresh collected earlier instead of inserting a
#: second copy of it.
BOOK_COLUMNS: tuple[str, ...] = (
    "slug",
    "upc",
    "title",
    "category",
    "price_incl_tax",
    "price_excl_tax",
    "tax",
    "currency",
    "rating",
    "in_stock",
    "stock_qty",
    "availability_text",
    "review_count",
    "description",
    "image_url",
    "product_url",
    "source_url",
    "scraped_at",
    "run_id",
)

#: Columns that must be present and non-null for a record to be considered valid.
REQUIRED_COLUMNS: tuple[str, ...] = (
    "slug",
    "title",
    "price_incl_tax",
    "rating",
    "product_url",
    "scraped_at",
)

RATING_WORDS = {
    "One": 1,
    "Two": 2,
    "Three": 3,
    "Four": 4,
    "Five": 5,
    "Zero": 0,
}

RUN_RUNNING = "running"
RUN_SUCCESS = "success"
RUN_PARTIAL = "partial"
RUN_FAILED = "failed"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ParseError(Exception):
    """Raised when the source markup no longer matches our selectors.

    Carries the selector that failed so the app can report *which* part of the
    page changed rather than a generic failure.
    """

    def __init__(self, selector: str, url: str | None = None) -> None:
        self.selector = selector
        self.url = url
        where = f" on {url}" if url else ""
        super().__init__(f"Expected element not found{where}: {selector}")


@dataclass
class PageFailure:
    """One listing or detail page that could not be fetched or parsed."""

    url: str
    stage: str  # "listing" | "detail"
    reason: str

    def as_dict(self) -> dict[str, str]:
        return {"url": self.url, "stage": self.stage, "reason": self.reason}


@dataclass
class ScrapeProgress:
    """Progress event emitted during a run so the UI can render a live status."""

    completed: int
    total: int
    message: str

    @property
    def fraction(self) -> float:
        return 0.0 if self.total <= 0 else min(1.0, self.completed / self.total)


@dataclass
class ScrapeResult:
    """Everything a refresh produced, including partial failures."""

    run_id: str
    started_at: datetime
    finished_at: datetime | None = None
    records: list[dict[str, Any]] = field(default_factory=list)
    failures: list[PageFailure] = field(default_factory=list)
    pages_requested: int = 0
    pages_ok: int = 0
    mode: str = "listing"

    @property
    def pages_failed(self) -> int:
        return len({f.url for f in self.failures if f.stage == "listing"})

    @property
    def status(self) -> str:
        if not self.records:
            return RUN_FAILED
        return RUN_PARTIAL if self.failures else RUN_SUCCESS

    def duration_seconds(self) -> float:
        end = self.finished_at or utcnow()
        return (end - self.started_at).total_seconds()
