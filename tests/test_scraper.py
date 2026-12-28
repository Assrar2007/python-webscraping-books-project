"""Fetch policy and run orchestration — exercised against a fake HTTP layer.

No test in this file touches the network.
"""

from __future__ import annotations

import pytest
import requests

from booksapp.config import FetchConfig
from booksapp.fetcher import Fetcher, FetchError
from booksapp.scraper import listing_url, scrape, slug_for

FAST = FetchConfig(timeout=1, max_retries=2, backoff_factor=0.0, min_interval=0.0)


class FakeResponse:
    def __init__(self, status_code=200, text="", encoding="utf-8"):
        self.status_code = status_code
        self.text = text
        self.encoding = encoding
        self.apparent_encoding = "utf-8"


class FakeSession:
    """Records every request and replays a scripted response per URL."""

    def __init__(self, handler):
        self.handler = handler
        self.calls: list[str] = []
        self.headers: dict[str, str] = {}

    def get(self, url, timeout=None):
        self.calls.append(url)
        return self.handler(url, len([c for c in self.calls if c == url]))

    def close(self):
        pass


def fetcher_for(handler, config: FetchConfig = FAST) -> Fetcher:
    return Fetcher(config=config, session=FakeSession(handler))


class TestFetcher:
    def test_sends_an_identifying_user_agent(self):
        fetcher = fetcher_for(lambda url, n: FakeResponse(text="ok"))
        assert "books-catalog-workspace" in fetcher.session.headers["User-Agent"]

    def test_returns_html(self):
        assert (
            fetcher_for(lambda url, n: FakeResponse(text="<html>hi</html>")).get_html("u")
            == "<html>hi</html>"
        )

    def test_fixes_the_undeclared_utf8_encoding(self):
        """The source omits charset, so requests guesses latin-1 and we override it."""
        response = FakeResponse(text="£", encoding="ISO-8859-1")
        fetcher = fetcher_for(lambda url, n: response)
        fetcher.get_html("u")
        assert response.encoding == "utf-8"

    @pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
    def test_retries_transient_statuses(self, status):
        def handler(url, attempt):
            return FakeResponse(text="ok") if attempt > 2 else FakeResponse(status_code=status)

        fetcher = fetcher_for(handler)
        assert fetcher.get_html("u") == "ok"
        assert len(fetcher.session.calls) == 3

    @pytest.mark.parametrize("status", [403, 404, 410])
    def test_does_not_retry_client_errors(self, status):
        fetcher = fetcher_for(lambda url, n: FakeResponse(status_code=status))
        with pytest.raises(FetchError, match=str(status)):
            fetcher.get_html("u")
        assert len(fetcher.session.calls) == 1, "a block must never be retried around"

    def test_retries_connection_errors_then_gives_up(self):
        def handler(url, attempt):
            raise requests.ConnectionError("boom")

        fetcher = fetcher_for(handler)
        with pytest.raises(FetchError, match="Gave up"):
            fetcher.get_html("u")
        assert len(fetcher.session.calls) == FAST.max_retries + 1

    def test_recovers_after_a_transient_connection_error(self):
        def handler(url, attempt):
            if attempt == 1:
                raise requests.Timeout("slow")
            return FakeResponse(text="ok")

        assert fetcher_for(handler).get_html("u") == "ok"

    def test_rate_limit_spaces_requests(self):
        import time

        fetcher = fetcher_for(
            lambda url, n: FakeResponse(text="ok"),
            FetchConfig(timeout=1, max_retries=0, backoff_factor=0.0, min_interval=0.05),
        )
        start = time.monotonic()
        for _ in range(3):
            fetcher.get_html("u")
        assert time.monotonic() - start >= 0.08


class TestScrape:
    def _handler(self, listing_html, detail_html, fail_urls=()):
        def handler(url, attempt):
            if url in fail_urls:
                return FakeResponse(status_code=404)
            return FakeResponse(text=detail_html if "page-" not in url else listing_html)

        return handler

    def test_listing_mode_keys_on_the_slug_with_no_upc(self, listing_html, detail_html):
        result = scrape(
            pages=1,
            with_details=False,
            fetcher=fetcher_for(self._handler(listing_html, detail_html)),
        )
        assert result.status == "success"
        assert len(result.records) == 3
        slugs = [r["slug"] for r in result.records]
        assert slugs == [
            "a-light-in-the-attic_1000",
            "tipping-the-velvet_999",
            "soumission_998",
        ]
        assert all(r["upc"] is None for r in result.records)
        assert all(r.get("category") is None for r in result.records)

    def test_detail_mode_enriches_every_record(self, listing_html, detail_html):
        result = scrape(
            pages=1,
            with_details=True,
            fetcher=fetcher_for(self._handler(listing_html, detail_html)),
        )
        assert result.status == "success"
        assert all(r["upc"] == "a897fe39b1053632" for r in result.records)
        assert all(r["category"] == "Poetry" for r in result.records)
        # The key still comes from each book's own listing URL, not the detail body.
        assert len({r["slug"] for r in result.records}) == 3

    def test_every_record_carries_provenance(self, listing_html, detail_html):
        result = scrape(
            pages=1,
            with_details=False,
            fetcher=fetcher_for(self._handler(listing_html, detail_html)),
        )
        for record in result.records:
            assert record["run_id"] == result.run_id
            assert record["scraped_at"] is not None
            assert record["source_url"] == listing_url(1)

    def test_a_failed_listing_page_does_not_lose_the_others(self, listing_html, detail_html):
        handler = self._handler(listing_html, detail_html, fail_urls={listing_url(2)})
        result = scrape(pages=3, with_details=False, fetcher=fetcher_for(handler))
        assert result.status == "partial"
        assert len(result.records) == 6  # pages 1 and 3
        assert result.pages_ok == 2 and result.pages_failed == 1
        assert result.failures[0].stage == "listing"

    def test_a_failed_detail_page_keeps_the_listing_record(self, listing_html, detail_html):
        def handler(url, attempt):
            if "page-" in url:
                return FakeResponse(text=listing_html)
            return FakeResponse(status_code=500)

        result = scrape(pages=1, with_details=True, fetcher=fetcher_for(handler))
        assert result.status == "partial"
        assert len(result.records) == 3
        assert all(r["slug"] for r in result.records), "the key survives a failed detail page"
        assert all(r["upc"] is None for r in result.records)
        assert all(f.stage == "detail" for f in result.failures)

    def test_total_failure_reports_failed(self, listing_html, detail_html):
        result = scrape(
            pages=2,
            with_details=False,
            fetcher=fetcher_for(lambda url, n: FakeResponse(status_code=404)),
        )
        assert result.status == "failed"
        assert result.records == []
        assert len(result.failures) == 2

    def test_markup_change_is_reported_per_page(self):
        result = scrape(
            pages=1,
            with_details=False,
            fetcher=fetcher_for(lambda url, n: FakeResponse(text="<html>redesigned</html>")),
        )
        assert result.status == "failed"
        assert "article.product_pod" in result.failures[0].reason

    def test_progress_reaches_completion(self, listing_html, detail_html):
        events = []
        scrape(
            pages=2,
            with_details=False,
            fetcher=fetcher_for(self._handler(listing_html, detail_html)),
            on_progress=events.append,
        )
        assert events
        assert events[-1].fraction == 1.0
        assert all(0.0 <= e.fraction <= 1.0 for e in events)

    def test_page_count_is_clamped_to_what_the_source_publishes(self, listing_html, detail_html):
        fetcher = fetcher_for(self._handler(listing_html, detail_html))
        result = scrape(pages=9999, with_details=False, fetcher=fetcher)
        assert result.pages_requested == 50

    def test_detail_limit_caps_requests(self, listing_html, detail_html):
        fetcher = fetcher_for(self._handler(listing_html, detail_html))
        scrape(pages=1, with_details=True, fetcher=fetcher, detail_limit=1)
        assert len(fetcher.session.calls) == 2  # one listing + one detail

    def test_repeated_runs_produce_the_same_keys(self, listing_html, detail_html):
        handler = self._handler(listing_html, detail_html)
        first = scrape(pages=1, with_details=True, fetcher=fetcher_for(handler))
        second = scrape(pages=1, with_details=True, fetcher=fetcher_for(handler))
        assert [r["slug"] for r in first.records] == [r["slug"] for r in second.records]
        assert first.run_id != second.run_id


class TestSlugKey:
    def test_uses_the_url_slug(self):
        key = slug_for("https://books.toscrape.com/catalogue/sharp-objects_997/index.html")
        assert key == "sharp-objects_997"

    def test_falls_back_to_the_whole_url(self):
        assert slug_for("https://example.com/other") == "https://example.com/other"

    def test_none(self):
        assert slug_for(None) is None
