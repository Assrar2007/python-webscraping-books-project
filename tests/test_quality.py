"""Data-quality reporting."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from booksapp.normalize import empty_frame, normalize_records
from booksapp.quality import build_report, invalid_rows

NOW = datetime.now(timezone.utc)


def record(**overrides):
    base = {
        "slug": "a-book_1",
        "title": "A Book",
        "category": "Poetry",
        "price_incl_tax": 10.0,
        "rating": 3,
        "in_stock": True,
        "product_url": "https://x/a",
        "scraped_at": NOW,
    }
    base.update(overrides)
    return base


class TestReport:
    def test_clean_catalog(self):
        report = build_report(normalize_records([record(), record(slug="b")]))
        assert report.total_rows == 2
        assert report.valid_rows == 2
        assert report.invalid_rows == 0
        assert report.duplicate_rows == 0
        assert report.stale_rows == 0
        assert report.completeness == 1.0

    def test_counts_invalid_rows(self):
        report = build_report(normalize_records([record(), record(slug="b", price_incl_tax=None)]))
        assert report.invalid_rows == 1 and report.valid_rows == 1

    def test_counts_duplicates(self):
        report = build_report(normalize_records([record(), record(), record(slug="b")]))
        assert report.duplicate_rows == 1

    def test_counts_stale_rows(self):
        old = NOW - timedelta(days=40)
        report = build_report(
            normalize_records([record(), record(slug="b", scraped_at=old)]), stale_after_days=7
        )
        assert report.stale_rows == 1

    def test_rows_without_a_timestamp_count_as_stale(self):
        report = build_report(normalize_records([record(scraped_at=None)]))
        assert report.stale_rows == 1

    def test_missing_by_column(self):
        report = build_report(normalize_records([record(category=None), record(slug="b")]))
        assert report.missing_by_column["category"] == 1
        assert report.missing_by_column["title"] == 0

    def test_completeness_drops_with_missing_required_cells(self):
        report = build_report(normalize_records([record(title=None)]))
        assert 0.0 < report.completeness < 1.0

    def test_missing_frame_shape(self):
        frame = build_report(normalize_records([record()])).missing_frame()
        assert list(frame.columns) == ["column", "missing", "missing_pct", "required"]
        assert frame.loc[frame["column"] == "slug", "required"].iloc[0]

    def test_empty_catalog(self):
        report = build_report(empty_frame())
        assert report.total_rows == 0
        assert report.completeness == 0.0
        assert report.missing_frame().empty is False


class TestInvalidRows:
    def test_explains_why(self):
        bad = invalid_rows(normalize_records([record(), record(slug="b", title=None)]))
        assert len(bad) == 1
        assert "missing title" in bad["issue"].iloc[0]

    def test_flags_rating_out_of_range(self):
        bad = invalid_rows(normalize_records([record(rating=9)]))
        assert "rating out of range" in bad["issue"].iloc[0]

    def test_clean_catalog_has_none(self):
        assert invalid_rows(normalize_records([record()])).empty
