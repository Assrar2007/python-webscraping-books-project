"""Filtering, sorting, pagination and aggregations used by the UI.

Kept free of Streamlit imports so every behaviour here is unit-testable.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

SORT_OPTIONS: dict[str, tuple[str, bool]] = {
    "Title (A-Z)": ("title", True),
    "Title (Z-A)": ("title", False),
    "Price: low to high": ("price_incl_tax", True),
    "Price: high to low": ("price_incl_tax", False),
    "Rating: high to low": ("rating", False),
    "Rating: low to high": ("rating", True),
    "Stock: most first": ("stock_qty", False),
    "Recently scraped": ("scraped_at", False),
}


@dataclass
class CatalogFilters:
    """A reproducible set of catalog filters (also what 'saved views' store)."""

    search: str = ""
    categories: list[str] = field(default_factory=list)
    ratings: list[int] = field(default_factory=list)
    price_range: tuple[float, float] | None = None
    availability: str = "Any"  # "Any" | "In stock" | "Out of stock"
    sort_by: str = "Title (A-Z)"

    def describe(self) -> str:
        parts: list[str] = []
        if self.search:
            parts.append(f'search "{self.search}"')
        if self.categories:
            parts.append(f"{len(self.categories)} categories")
        if self.ratings:
            parts.append("rating " + ", ".join(f"{r}★" for r in sorted(self.ratings)))
        if self.price_range:
            parts.append(f"£{self.price_range[0]:.2f}-£{self.price_range[1]:.2f}")
        if self.availability != "Any":
            parts.append(self.availability.lower())
        return ", ".join(parts) if parts else "no filters"


def apply_filters(frame: pd.DataFrame, filters: CatalogFilters) -> pd.DataFrame:
    """Apply search/filters/sort. Always returns a new frame."""
    if frame is None or frame.empty:
        return frame
    result = frame

    if filters.search:
        needle = filters.search.strip()
        if needle:
            haystack = (
                result["title"].fillna("")
                + " "
                + result["category"].fillna("")
                + " "
                + result["description"].fillna("")
            )
            result = result[haystack.str.contains(needle, case=False, regex=False, na=False)]

    if filters.categories:
        result = result[result["category"].isin(filters.categories)]
    if filters.ratings:
        result = result[result["rating"].isin(filters.ratings)]
    if filters.price_range:
        low, high = filters.price_range
        price = result["price_incl_tax"]
        result = result[price.notna() & (price >= low) & (price <= high)]
    if filters.availability == "In stock":
        result = result[result["in_stock"].fillna(False)]
    elif filters.availability == "Out of stock":
        result = result[~result["in_stock"].fillna(False)]

    column, ascending = SORT_OPTIONS.get(filters.sort_by, SORT_OPTIONS["Title (A-Z)"])
    if column in result.columns:
        result = result.sort_values(column, ascending=ascending, na_position="last")
    return result.reset_index(drop=True)


def paginate(frame: pd.DataFrame, page: int, page_size: int) -> tuple[pd.DataFrame, int]:
    """Return ``(page_rows, total_pages)``; ``page`` is 1-based and clamped."""
    if frame is None or frame.empty:
        return frame, 1
    total_pages = max(1, -(-len(frame) // max(1, page_size)))
    page = max(1, min(int(page), total_pages))
    start = (page - 1) * page_size
    return frame.iloc[start : start + page_size].copy(), total_pages


def kpis(frame: pd.DataFrame) -> dict[str, float | int | None]:
    """Headline numbers for the overview. ``None`` where undefined."""
    if frame is None or frame.empty:
        return {
            "books": 0,
            "categories": 0,
            "median_price": None,
            "mean_price": None,
            "min_price": None,
            "max_price": None,
            "mean_rating": None,
            "in_stock_pct": None,
            "total_stock": None,
        }
    price = frame["price_incl_tax"].dropna()
    rating = frame["rating"].dropna()
    in_stock = frame["in_stock"].dropna()
    return {
        "books": len(frame),
        "categories": int(frame["category"].nunique(dropna=True)),
        "median_price": float(price.median()) if not price.empty else None,
        "mean_price": float(price.mean()) if not price.empty else None,
        "min_price": float(price.min()) if not price.empty else None,
        "max_price": float(price.max()) if not price.empty else None,
        "mean_rating": float(rating.mean()) if not rating.empty else None,
        "in_stock_pct": float(in_stock.mean() * 100) if not in_stock.empty else None,
        "total_stock": int(frame["stock_qty"].dropna().sum())
        if frame["stock_qty"].notna().any()
        else None,
    }


def category_summary(frame: pd.DataFrame) -> pd.DataFrame:
    """Per-category counts, price statistics and mean rating."""
    if frame is None or frame.empty or frame["category"].isna().all():
        return pd.DataFrame(
            columns=[
                "category",
                "books",
                "median_price",
                "mean_price",
                "mean_rating",
                "in_stock_pct",
            ]
        )
    grouped = frame.dropna(subset=["category"]).groupby("category", dropna=True)
    summary = grouped.agg(
        books=("slug", "count"),
        median_price=("price_incl_tax", "median"),
        mean_price=("price_incl_tax", "mean"),
        mean_rating=("rating", "mean"),
    ).reset_index()
    stock = grouped["in_stock"].apply(
        lambda s: float(s.dropna().mean() * 100) if s.notna().any() else None
    )
    summary["in_stock_pct"] = summary["category"].map(stock)
    return summary.sort_values("books", ascending=False).reset_index(drop=True)


def rating_distribution(frame: pd.DataFrame) -> pd.DataFrame:
    """Book counts per star rating, with every 1-5 bucket present."""
    base = pd.DataFrame({"rating": [1, 2, 3, 4, 5]})
    if frame is None or frame.empty:
        base["books"] = 0
        return base
    counts = frame.dropna(subset=["rating"]).groupby("rating").size().reset_index(name="books")
    counts["rating"] = counts["rating"].astype(int)
    merged = base.merge(counts, on="rating", how="left")
    merged["books"] = merged["books"].fillna(0).astype(int)
    return merged


def price_histogram(frame: pd.DataFrame, bins: int = 12) -> pd.DataFrame:
    """Equal-width price buckets with a human-readable label per bucket."""
    empty = pd.DataFrame(columns=["bucket", "books", "lower", "upper"])
    if frame is None or frame.empty:
        return empty
    price = frame["price_incl_tax"].dropna().astype(float)
    if price.empty:
        return empty
    if price.nunique() == 1:
        value = float(price.iloc[0])
        return pd.DataFrame(
            [{"bucket": f"£{value:.2f}", "books": len(price), "lower": value, "upper": value}]
        )
    cut = pd.cut(price, bins=bins)
    counts = cut.value_counts().sort_index()
    rows = [
        {
            "bucket": f"£{interval.left:.2f}-£{interval.right:.2f}",
            "books": int(count),
            "lower": float(interval.left),
            "upper": float(interval.right),
        }
        for interval, count in counts.items()
    ]
    return pd.DataFrame(rows)


def price_by_rating(frame: pd.DataFrame) -> pd.DataFrame:
    """Median price per star rating — the honest way to read any relationship."""
    if frame is None or frame.empty:
        return pd.DataFrame(columns=["rating", "median_price", "books"])
    subset = frame.dropna(subset=["rating", "price_incl_tax"])
    if subset.empty:
        return pd.DataFrame(columns=["rating", "median_price", "books"])
    out = (
        subset.groupby("rating")
        .agg(median_price=("price_incl_tax", "median"), books=("slug", "count"))
        .reset_index()
    )
    out["rating"] = out["rating"].astype(int)
    return out


def availability_summary(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame(columns=["status", "books"])
    in_stock = int(frame["in_stock"].fillna(False).sum())
    unknown = int(frame["in_stock"].isna().sum())
    rows = [
        {"status": "In stock", "books": in_stock},
        {"status": "Out of stock", "books": len(frame) - in_stock - unknown},
    ]
    if unknown:
        rows.append({"status": "Unknown", "books": unknown})
    return pd.DataFrame(rows)
