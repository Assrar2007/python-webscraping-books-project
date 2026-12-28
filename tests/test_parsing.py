"""Selector-level tests against saved copies of the real source markup."""

from __future__ import annotations

import pytest

from booksapp.models import ParseError
from booksapp.parsing import (
    parse_availability,
    parse_detail_page,
    parse_listing_page,
    parse_page_count,
    parse_price,
    parse_rating,
)

LISTING_URL = "https://books.toscrape.com/catalogue/page-1.html"
DETAIL_URL = "https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html"


class TestPrice:
    @pytest.mark.parametrize(
        "raw, expected",
        [
            ("£51.77", 51.77),
            ("\u00c2\u00a351.77", 51.77),  # mojibake from an undeclared charset
            ("51.77", 51.77),
            ("£0.00", 0.0),
        ],
    )
    def test_amount(self, raw, expected):
        assert parse_price(raw)[0] == expected

    def test_currency_symbol(self):
        assert parse_price("£51.77")[1] == "£"
        assert parse_price("\u00c2\u00a351.77")[1] == "\u00a3"

    @pytest.mark.parametrize("raw", [None, "", "free", "n/a"])
    def test_unparseable(self, raw):
        assert parse_price(raw) == (None, None)


class TestRating:
    def test_known_words(self):
        assert parse_rating(["star-rating", "Three"]) == 3
        assert parse_rating(["star-rating", "Five"]) == 5

    def test_unknown(self):
        assert parse_rating(["star-rating"]) is None
        assert parse_rating(None) is None


class TestAvailability:
    def test_with_quantity(self):
        in_stock, qty, text = parse_availability("In stock (22 available)")
        assert (in_stock, qty) == (True, 22)
        assert text == "In stock (22 available)"

    def test_without_quantity(self):
        assert parse_availability("  In stock  ") == (True, None, "In stock")

    def test_out_of_stock(self):
        in_stock, qty, _ = parse_availability("Out of stock")
        assert in_stock is False and qty is None

    def test_missing(self):
        assert parse_availability(None) == (False, None, "Unknown")


class TestListingPage:
    def test_extracts_every_article(self, listing_html):
        books = parse_listing_page(listing_html, LISTING_URL)
        assert len(books) == 3

    def test_first_record(self, listing_html):
        book = parse_listing_page(listing_html, LISTING_URL)[0]
        assert book["title"] == "A Light in the Attic"
        assert book["price_incl_tax"] == 51.77
        assert book["rating"] == 3
        assert book["in_stock"] is True
        assert book["product_url"].endswith("a-light-in-the-attic_1000/index.html")
        assert book["product_url"].startswith("https://books.toscrape.com/")
        assert book["source_url"] == LISTING_URL
        assert book["image_url"].startswith("https://books.toscrape.com/")

    def test_page_count(self, listing_html):
        assert parse_page_count(listing_html) == 50

    def test_markup_change_is_named(self):
        with pytest.raises(ParseError) as excinfo:
            parse_listing_page("<html><body><p>redesigned</p></body></html>", LISTING_URL)
        assert excinfo.value.selector == "article.product_pod"
        assert LISTING_URL in str(excinfo.value)


class TestDetailPage:
    def test_full_record(self, detail_html):
        book = parse_detail_page(detail_html, DETAIL_URL)
        assert book["upc"] == "a897fe39b1053632"
        assert book["title"] == "A Light in the Attic"
        assert book["category"] == "Poetry"
        assert book["price_incl_tax"] == 51.77
        assert book["price_excl_tax"] == 51.77
        assert book["tax"] == 0.0
        assert book["rating"] == 3
        assert book["stock_qty"] == 22
        assert book["in_stock"] is True
        assert book["review_count"] == 0
        assert book["product_url"] == DETAIL_URL

    def test_description_is_cleaned(self, detail_html):
        description = parse_detail_page(detail_html, DETAIL_URL)["description"]
        assert description
        assert not description.endswith("...more")
        assert "\n" not in description

    def test_missing_upc_is_named(self):
        with pytest.raises(ParseError) as excinfo:
            parse_detail_page("<html><body></body></html>", DETAIL_URL)
        assert "UPC" in excinfo.value.selector
