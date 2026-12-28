"""Typing, validation and deduplication."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from booksapp.models import BOOK_COLUMNS
from booksapp.normalize import (
    deduplicate,
    duplicate_count,
    empty_frame,
    invalid_mask,
    normalize_category,
    normalize_records,
    normalize_text,
    split_valid,
)

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def record(**overrides):
    base = {
        "slug": "a-book_1",
        "title": "A Book",
        "category": "Poetry",
        "price_incl_tax": 10.5,
        "rating": 3,
        "in_stock": True,
        "product_url": "https://books.toscrape.com/catalogue/a-book_1/index.html",
        "scraped_at": NOW,
    }
    base.update(overrides)
    return base


class TestNormalizeText:
    @pytest.mark.parametrize(
        "raw, expected",
        [
            ("  spaced   out  ", "spaced out"),
            ("Pr\u00c2ice", "Price"),
            ("", None),
            (None, None),
            ("line\nbreak", "line break"),
        ],
    )
    def test_cases(self, raw, expected):
        assert normalize_text(raw) == expected

    def test_category_casing_is_unified(self):
        assert normalize_category("poetry") == normalize_category("POETRY") == "Poetry"
        assert normalize_category("Historical Fiction") == "Historical Fiction"


class TestNormalizeRecords:
    def test_schema_is_complete_and_ordered(self):
        frame = normalize_records([record()])
        assert list(frame.columns) == list(BOOK_COLUMNS)

    def test_dtypes(self):
        frame = normalize_records([record()])
        assert frame["price_incl_tax"].dtype == "Float64"
        assert frame["rating"].dtype == "Int64"
        assert frame["in_stock"].dtype == "boolean"
        assert str(frame["scraped_at"].dtype).startswith("datetime64")

    def test_coerces_strings_to_numbers(self):
        frame = normalize_records([record(price_incl_tax="12.75", rating="4")])
        assert frame["price_incl_tax"].iloc[0] == 12.75
        assert frame["rating"].iloc[0] == 4

    def test_unparseable_numbers_become_na(self):
        frame = normalize_records([record(price_incl_tax="free")])
        assert pd.isna(frame["price_incl_tax"].iloc[0])

    @pytest.mark.parametrize(
        "raw, expected", [("true", True), ("In stock", True), ("false", False), (0, False)]
    )
    def test_boolean_coercion(self, raw, expected):
        assert bool(normalize_records([record(in_stock=raw)])["in_stock"].iloc[0]) == expected

    def test_currency_defaults_to_pound(self):
        assert normalize_records([record()])["currency"].iloc[0] == "£"

    def test_empty_frame_has_schema(self):
        frame = empty_frame()
        assert frame.empty and list(frame.columns) == list(BOOK_COLUMNS)


class TestValidation:
    @pytest.mark.parametrize(
        "overrides",
        [
            {"slug": None, "product_url": None},
            {"title": None},
            {"price_incl_tax": None},
            {"price_incl_tax": -1.0},
            {"rating": 9},
            {"product_url": None},
            {"scraped_at": None},
        ],
    )
    def test_rejects(self, overrides):
        frame = normalize_records([record(**overrides)])
        assert bool(invalid_mask(frame).iloc[0]) is True

    def test_accepts_a_good_record(self):
        assert not invalid_mask(normalize_records([record()])).any()

    def test_split_keeps_both_sides(self):
        frame = normalize_records([record(), record(slug="z", title=None)])
        valid, invalid = split_valid(frame)
        assert len(valid) == 1 and len(invalid) == 1

    def test_optional_detail_fields_may_be_missing(self):
        frame = normalize_records([record(category=None, description=None, stock_qty=None)])
        assert not invalid_mask(frame).any()


class TestDeduplicate:
    def test_keeps_newest_per_slug(self):
        older = record(title="Old", scraped_at=NOW - timedelta(days=2))
        newer = record(title="New", scraped_at=NOW)
        result = deduplicate(normalize_records([older, newer]))
        assert len(result) == 1
        assert result["title"].iloc[0] == "New"

    def test_distinct_slugs_are_kept(self):
        result = deduplicate(normalize_records([record(), record(slug="other")]))
        assert len(result) == 2

    def test_is_idempotent(self):
        frame = normalize_records([record(), record(), record(slug="other")])
        once = deduplicate(frame)
        assert len(once) == 2
        assert len(deduplicate(once)) == 2

    def test_rows_without_a_key_survive(self):
        result = deduplicate(
            normalize_records(
                [record(slug=None, product_url=None), record(slug=None, product_url=None)]
            )
        )
        assert len(result) == 2

    def test_duplicate_count(self):
        assert duplicate_count(normalize_records([record(), record(), record(slug="b")])) == 1
        assert duplicate_count(empty_frame()) == 0
