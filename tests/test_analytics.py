"""Filtering, sorting, pagination and the aggregations behind every chart."""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import pytest

from booksapp.analytics import (
    CatalogFilters,
    apply_filters,
    availability_summary,
    category_summary,
    kpis,
    paginate,
    price_by_rating,
    price_histogram,
    rating_distribution,
)
from booksapp.normalize import empty_frame, normalize_records

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture()
def catalog():
    rows = [
        dict(
            slug="a",
            title="Dune",
            category="Science Fiction",
            price_incl_tax=10.0,
            rating=5,
            in_stock=True,
            stock_qty=5,
            description="Desert planet",
            product_url="https://x/a",
            scraped_at=NOW,
        ),
        dict(
            slug="b",
            title="Poems",
            category="Poetry",
            price_incl_tax=20.0,
            rating=3,
            in_stock=True,
            stock_qty=2,
            description="Verse",
            product_url="https://x/b",
            scraped_at=NOW,
        ),
        dict(
            slug="c",
            title="Dune Messiah",
            category="Science Fiction",
            price_incl_tax=30.0,
            rating=1,
            in_stock=False,
            stock_qty=0,
            description="Sequel",
            product_url="https://x/c",
            scraped_at=NOW,
        ),
        dict(
            slug="d",
            title="Atlas",
            category="Travel",
            price_incl_tax=40.0,
            rating=5,
            in_stock=True,
            stock_qty=9,
            description="Maps",
            product_url="https://x/d",
            scraped_at=NOW,
        ),
    ]
    return normalize_records(rows)


class TestFilters:
    def test_no_filters_returns_everything(self, catalog):
        assert len(apply_filters(catalog, CatalogFilters())) == 4

    def test_search_matches_title_case_insensitively(self, catalog):
        result = apply_filters(catalog, CatalogFilters(search="dune"))
        assert set(result["slug"]) == {"a", "c"}

    def test_search_matches_description_and_category(self, catalog):
        assert set(apply_filters(catalog, CatalogFilters(search="Maps"))["slug"]) == {"d"}
        assert len(apply_filters(catalog, CatalogFilters(search="Science"))) == 2

    def test_search_treats_regex_characters_literally(self, catalog):
        assert apply_filters(catalog, CatalogFilters(search="Du(ne")).empty

    def test_category_filter(self, catalog):
        result = apply_filters(catalog, CatalogFilters(categories=["Poetry", "Travel"]))
        assert set(result["slug"]) == {"b", "d"}

    def test_rating_filter(self, catalog):
        assert set(apply_filters(catalog, CatalogFilters(ratings=[5]))["slug"]) == {"a", "d"}

    def test_price_range_is_inclusive(self, catalog):
        result = apply_filters(catalog, CatalogFilters(price_range=(20.0, 30.0)))
        assert set(result["slug"]) == {"b", "c"}

    def test_availability(self, catalog):
        assert len(apply_filters(catalog, CatalogFilters(availability="In stock"))) == 3
        assert set(apply_filters(catalog, CatalogFilters(availability="Out of stock"))["slug"]) == {
            "c"
        }

    def test_filters_combine(self, catalog):
        result = apply_filters(
            catalog,
            CatalogFilters(categories=["Science Fiction"], ratings=[5], availability="In stock"),
        )
        assert set(result["slug"]) == {"a"}

    def test_contradictory_filters_give_an_empty_frame(self, catalog):
        result = apply_filters(catalog, CatalogFilters(categories=["Poetry"], ratings=[5]))
        assert result.empty and list(result.columns) == list(catalog.columns)

    def test_original_frame_is_not_mutated(self, catalog):
        before = catalog.copy()
        apply_filters(catalog, CatalogFilters(search="dune", ratings=[5]))
        pd.testing.assert_frame_equal(catalog, before)

    @pytest.mark.parametrize(
        "sort_by, first",
        [
            ("Title (A-Z)", "Atlas"),
            ("Title (Z-A)", "Poems"),
            ("Price: low to high", "Dune"),
            ("Price: high to low", "Atlas"),
            ("Rating: high to low", 5),
        ],
    )
    def test_sorting(self, catalog, sort_by, first):
        result = apply_filters(catalog, CatalogFilters(sort_by=sort_by))
        column = "rating" if isinstance(first, int) else "title"
        assert result[column].iloc[0] == first

    def test_describe_is_human_readable(self):
        assert CatalogFilters().describe() == "no filters"
        assert "search" in CatalogFilters(search="dune").describe()

    def test_empty_input(self):
        assert apply_filters(empty_frame(), CatalogFilters(search="x")).empty


class TestPaginate:
    def test_splits_into_pages(self, catalog):
        page, total = paginate(catalog, 1, 3)
        assert len(page) == 3 and total == 2

    def test_last_page_is_partial(self, catalog):
        page, total = paginate(catalog, 2, 3)
        assert len(page) == 1 and total == 2

    @pytest.mark.parametrize("requested", [0, -5, 99])
    def test_out_of_range_pages_are_clamped(self, catalog, requested):
        page, _ = paginate(catalog, requested, 3)
        assert not page.empty

    def test_empty_frame(self):
        page, total = paginate(empty_frame(), 1, 10)
        assert page.empty and total == 1


class TestKpis:
    def test_values(self, catalog):
        result = kpis(catalog)
        assert result["books"] == 4
        assert result["categories"] == 3
        assert result["median_price"] == 25.0
        assert result["min_price"] == 10.0 and result["max_price"] == 40.0
        assert result["mean_rating"] == 3.5
        assert result["in_stock_pct"] == 75.0
        assert result["total_stock"] == 16

    def test_empty_frame_gives_no_fake_zeros(self):
        result = kpis(empty_frame())
        assert result["books"] == 0
        assert result["median_price"] is None
        assert result["mean_rating"] is None


class TestAggregations:
    def test_category_summary(self, catalog):
        summary = category_summary(catalog)
        assert list(summary["category"])[0] == "Science Fiction"  # most books first
        sci_fi = summary[summary["category"] == "Science Fiction"].iloc[0]
        assert sci_fi["books"] == 2
        assert sci_fi["median_price"] == 20.0
        assert sci_fi["in_stock_pct"] == 50.0

    def test_rating_distribution_includes_empty_buckets(self, catalog):
        dist = rating_distribution(catalog)
        assert list(dist["rating"]) == [1, 2, 3, 4, 5]
        assert dist.loc[dist["rating"] == 5, "books"].iloc[0] == 2
        assert dist.loc[dist["rating"] == 4, "books"].iloc[0] == 0

    def test_price_histogram_counts_every_book(self, catalog):
        hist = price_histogram(catalog, bins=4)
        assert hist["books"].sum() == 4
        assert set(hist.columns) == {"bucket", "books", "lower", "upper"}

    def test_price_histogram_handles_a_single_value(self):
        frame = normalize_records(
            [
                dict(
                    slug=str(i),
                    title="t",
                    price_incl_tax=9.0,
                    rating=3,
                    product_url="u",
                    scraped_at=NOW,
                )
                for i in range(3)
            ]
        )
        hist = price_histogram(frame)
        assert len(hist) == 1 and hist["books"].iloc[0] == 3

    def test_price_histogram_empty(self):
        assert price_histogram(empty_frame()).empty

    def test_price_by_rating(self, catalog):
        by_rating = price_by_rating(catalog)
        assert by_rating.loc[by_rating["rating"] == 5, "median_price"].iloc[0] == 25.0

    def test_availability_summary(self, catalog):
        summary = availability_summary(catalog)
        assert summary.set_index("status")["books"]["In stock"] == 3
        assert summary.set_index("status")["books"]["Out of stock"] == 1
