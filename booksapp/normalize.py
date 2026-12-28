"""Validation, typing and normalisation of raw scraped records.

Everything the storage layer and the app consume passes through
:func:`normalize_records`, so column types are the same whether a row came from
a fresh scrape, the committed seed snapshot, or the database.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import pandas as pd

from .models import BOOK_COLUMNS, REQUIRED_COLUMNS

_TEXT_COLUMNS = (
    "slug",
    "upc",
    "title",
    "category",
    "currency",
    "availability_text",
    "description",
    "image_url",
    "product_url",
    "source_url",
    "run_id",
)
_FLOAT_COLUMNS = ("price_incl_tax", "price_excl_tax", "tax")
_INT_COLUMNS = ("rating", "stock_qty", "review_count")


def normalize_text(value: Any) -> str | None:
    """Collapse whitespace, strip mojibake artefacts, map blanks to ``None``."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    text = str(value).replace("\u00c2", "").replace("\u0092", "'")
    text = " ".join(text.split())
    return text or None


def normalize_category(value: Any) -> str | None:
    """Title-case categories so ``poetry`` and ``Poetry`` are one bucket."""
    text = normalize_text(value)
    if text is None:
        return None
    return text.title() if text.isupper() or text.islower() else text


def normalize_url(value: Any) -> str | None:
    text = normalize_text(value)
    if text is None:
        return None
    return text.replace("/../", "/").rstrip()


def empty_frame() -> pd.DataFrame:
    """An empty, correctly typed catalog frame (used for empty states)."""
    return normalize_records([])


def normalize_records(records: Iterable[dict[str, Any]] | pd.DataFrame) -> pd.DataFrame:
    """Coerce raw records into the canonical typed catalog frame.

    Rows missing a required field are *not* dropped here — they are kept so the
    data-quality report can count them; :func:`split_valid` separates them.
    """
    frame = records.copy() if isinstance(records, pd.DataFrame) else pd.DataFrame(list(records))
    for column in BOOK_COLUMNS:
        if column not in frame.columns:
            frame[column] = None
    frame = frame[list(BOOK_COLUMNS)]

    for column in _TEXT_COLUMNS:
        frame[column] = frame[column].map(normalize_text)
    frame["category"] = frame["category"].map(normalize_category)
    for column in ("image_url", "product_url", "source_url"):
        frame[column] = frame[column].map(normalize_url)

    for column in _FLOAT_COLUMNS:
        frame[column] = pd.to_numeric(frame[column], errors="coerce").astype("Float64")
    for column in _INT_COLUMNS:
        frame[column] = pd.to_numeric(frame[column], errors="coerce").astype("Int64")

    frame["in_stock"] = frame["in_stock"].map(_to_bool).astype("boolean")
    frame["scraped_at"] = pd.to_datetime(frame["scraped_at"], errors="coerce", utc=True)

    # The key is derivable from the product URL, so a record that arrived
    # without one (older CSV, hand-built row) still lands on the right row.
    missing_slug = frame["slug"].isna() & frame["product_url"].notna()
    if missing_slug.any():
        frame.loc[missing_slug, "slug"] = frame.loc[missing_slug, "product_url"].map(_slug_from_url)

    frame["currency"] = frame["currency"].fillna("£")
    return frame.reset_index(drop=True)


def _slug_from_url(url: str | None) -> str | None:
    from .scraper import slug_for

    return slug_for(url)


def _to_bool(value: Any) -> bool | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"true", "1", "yes", "in stock"}:
        return True
    if text in {"false", "0", "no", "out of stock"}:
        return False
    return None


def invalid_mask(frame: pd.DataFrame) -> pd.Series:
    """Rows failing required-field or range checks."""
    if frame.empty:
        return pd.Series([], dtype="bool")
    mask = frame[list(REQUIRED_COLUMNS)].isna().any(axis=1)
    mask |= frame["price_incl_tax"].fillna(-1) < 0
    mask |= ~frame["rating"].fillna(-1).isin([0, 1, 2, 3, 4, 5])
    return mask


def split_valid(frame: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return ``(valid_rows, invalid_rows)``."""
    if frame.empty:
        return frame, frame
    mask = invalid_mask(frame)
    return frame.loc[~mask].reset_index(drop=True), frame.loc[mask].reset_index(drop=True)


def deduplicate(frame: pd.DataFrame) -> pd.DataFrame:
    """Keep one row per slug — the most recently scraped one.

    This is what makes repeated refreshes idempotent: scraping the same pages
    twice updates rows in place instead of appending duplicates.
    """
    if frame.empty or "slug" not in frame.columns:
        return frame
    keyed = frame[frame["slug"].notna()]
    unkeyed = frame[frame["slug"].isna()]
    keyed = (
        keyed.sort_values("scraped_at", na_position="first")
        .drop_duplicates(subset="slug", keep="last")
        .reset_index(drop=True)
    )
    if unkeyed.empty:
        return keyed
    return pd.concat([keyed, unkeyed], ignore_index=True)


def duplicate_count(frame: pd.DataFrame) -> int:
    """How many rows would be discarded by :func:`deduplicate`."""
    if frame.empty or "slug" not in frame.columns:
        return 0
    keyed = frame[frame["slug"].notna()]
    return int(keyed.duplicated(subset="slug").sum())
