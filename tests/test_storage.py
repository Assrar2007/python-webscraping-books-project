"""Upsert semantics, run history and seeding."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd

from booksapp.models import PageFailure, ScrapeResult
from booksapp.normalize import normalize_records
from booksapp.storage import CatalogStore, ensure_seeded, load_seed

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
        "source_url": "https://books.toscrape.com/catalogue/page-1.html",
        "scraped_at": NOW,
        "run_id": "run1",
    }
    base.update(overrides)
    return base


class TestUpsert:
    def test_insert_then_read_back(self, store: CatalogStore):
        new, updated = store.upsert_books(normalize_records([record()]))
        assert (new, updated) == (1, 0)
        books = store.load_books()
        assert len(books) == 1
        assert books["title"].iloc[0] == "A Book"
        assert books["category"].iloc[0] == "Poetry"
        assert books["price_incl_tax"].iloc[0] == 10.5

    def test_same_slug_updates_in_place(self, store: CatalogStore):
        store.upsert_books(normalize_records([record()]))
        new, updated = store.upsert_books(
            normalize_records(
                [record(title="Renamed", price_incl_tax=20.0, scraped_at=NOW + timedelta(days=1))]
            )
        )
        assert (new, updated) == (0, 1)
        books = store.load_books()
        assert len(books) == 1
        assert books["title"].iloc[0] == "Renamed"
        assert books["price_incl_tax"].iloc[0] == 20.0

    def test_repeated_scrape_is_idempotent(self, store: CatalogStore):
        batch = normalize_records([record(), record(slug="b"), record(slug="c")])
        store.upsert_books(batch)
        store.upsert_books(batch)
        store.upsert_books(batch)
        assert store.count() == 3

    def test_duplicates_within_one_batch_collapse(self, store: CatalogStore):
        store.upsert_books(
            normalize_records(
                [record(title="first"), record(title="second", scraped_at=NOW + timedelta(hours=1))]
            )
        )
        assert store.count() == 1
        assert store.load_books()["title"].iloc[0] == "second"

    def test_keyless_rows_are_skipped(self, store: CatalogStore):
        assert store.upsert_books(normalize_records([record(slug=None, product_url=None)])) == (
            0,
            0,
        )
        assert store.count() == 0

    def test_empty_frame_is_a_no_op(self, store: CatalogStore):
        assert store.upsert_books(normalize_records([])) == (0, 0)

    def test_listing_refresh_does_not_erase_detail_fields(self, store: CatalogStore):
        """The bug this guards: a fast listing run must not wipe a detail run."""
        store.upsert_books(
            normalize_records([record(upc="real-upc", category="Poetry", stock_qty=22)])
        )
        later = NOW + timedelta(days=1)
        # A listing-only record: same slug, no UPC, no category, new price.
        store.upsert_books(
            normalize_records(
                [
                    record(
                        upc=None,
                        category=None,
                        stock_qty=None,
                        price_incl_tax=99.0,
                        scraped_at=later,
                    )
                ]
            )
        )
        books = store.load_books()
        assert len(books) == 1, "listing and detail modes must share one row"
        row = books.iloc[0]
        assert row["price_incl_tax"] == 99.0, "listing fields are refreshed"
        assert row["category"] == "Poetry", "detail fields are preserved"
        assert row["upc"] == "real-upc"
        assert row["stock_qty"] == 22

    def test_detail_refresh_fills_in_what_listing_mode_missed(self, store: CatalogStore):
        store.upsert_books(normalize_records([record(upc=None, category=None)]))
        store.upsert_books(
            normalize_records(
                [record(upc="real-upc", category="Poetry", scraped_at=NOW + timedelta(days=1))]
            )
        )
        books = store.load_books()
        assert len(books) == 1
        assert books["upc"].iloc[0] == "real-upc"
        assert books["category"].iloc[0] == "Poetry"

    def test_provenance_round_trips(self, store: CatalogStore):
        store.upsert_books(normalize_records([record()]))
        books = store.load_books()
        assert books["source_url"].iloc[0].endswith("page-1.html")
        assert books["run_id"].iloc[0] == "run1"
        assert pd.notna(books["scraped_at"].iloc[0])


class TestApplyResult:
    def _result(self, records, failures=()):
        return ScrapeResult(
            run_id="run42",
            started_at=NOW,
            finished_at=NOW + timedelta(seconds=5),
            records=list(records),
            failures=list(failures),
            pages_requested=2,
            pages_ok=2,
            mode="detail",
        )

    def test_success(self, store: CatalogStore):
        outcome = store.apply_result(self._result([record(), record(slug="b")]))
        assert outcome["status"] == "success"
        assert outcome["new"] == 2 and outcome["invalid"] == 0
        assert store.count() == 2

    def test_partial_failure_keeps_valid_records(self, store: CatalogStore):
        outcome = store.apply_result(
            self._result(
                [record(), record(slug="b")],
                failures=[PageFailure("https://x/page-3.html", "listing", "HTTP 500")],
            )
        )
        assert outcome["status"] == "partial"
        assert store.count() == 2
        assert len(outcome["failures"]) == 1

    def test_invalid_records_are_counted_not_stored(self, store: CatalogStore):
        outcome = store.apply_result(self._result([record(), record(slug="b", title=None)]))
        assert outcome["invalid"] == 1
        assert store.count() == 1

    def test_run_history_is_written(self, store: CatalogStore):
        store.apply_result(self._result([record()]))
        runs = store.load_runs()
        assert len(runs) == 1
        assert runs["run_id"].iloc[0] == "run42"
        assert runs["status"].iloc[0] == "success"
        assert runs["books_new"].iloc[0] == 1
        assert runs["mode"].iloc[0] == "detail"

    def test_failed_run_is_recorded_with_no_rows(self, store: CatalogStore):
        outcome = store.apply_result(self._result([]))
        assert outcome["status"] == "failed"
        assert store.count() == 0
        assert len(store.load_runs()) == 1


class TestFreshness:
    def test_empty_store_is_stale(self, store: CatalogStore):
        assert store.last_scraped_at() is None
        assert store.is_stale() is True

    def test_recent_data_is_not_stale(self, store: CatalogStore):
        fresh = datetime.now(timezone.utc)
        store.upsert_books(normalize_records([record(scraped_at=fresh)]))
        assert store.is_stale(days=7) is False

    def test_old_data_is_stale(self, store: CatalogStore):
        old = datetime.now(timezone.utc) - timedelta(days=30)
        store.upsert_books(normalize_records([record(scraped_at=old)]))
        assert store.is_stale(days=7) is True


class TestSeed:
    def test_committed_snapshot_loads(self):
        seed = load_seed()
        assert len(seed) == 1000, "the committed snapshot should hold the full catalog"
        assert seed["slug"].is_unique
        assert seed["upc"].is_unique
        assert seed["category"].notna().all()
        assert seed["price_incl_tax"].notna().all()

    def test_seeding_an_empty_store(self, store: CatalogStore):
        assert ensure_seeded(store) is True
        assert store.count() == 1000

    def test_seeding_is_skipped_when_data_exists(self, store: CatalogStore):
        store.upsert_books(normalize_records([record()]))
        assert ensure_seeded(store) is False
        assert store.count() == 1
