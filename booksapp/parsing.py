"""Pure HTML -> dict extraction.

No network access and no pandas here, which keeps the selectors easy to unit
test against saved fixtures. Every selector that is essential raises
:class:`ParseError` naming itself, so a markup change on the source site is
reported precisely instead of silently producing empty columns.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from .models import RATING_WORDS, ParseError

_PRICE_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)")
_STOCK_RE = re.compile(r"\((\d+)\s+available\)", re.IGNORECASE)
_CURRENCY_RE = re.compile(r"^[^\d\s]+")


def make_soup(html: str) -> BeautifulSoup:
    """Parse with lxml, falling back to the stdlib parser if it is missing."""
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:  # pragma: no cover - only when lxml is unavailable
        return BeautifulSoup(html, "html.parser")


def parse_price(text: str | None) -> tuple[float | None, str | None]:
    """Return ``(amount, currency_symbol)`` from a price cell.

    The source serves UTF-8 without declaring it in the Content-Type header, so
    historical data contains mojibake such as ``Â£51.77``. Both that and a clean
    ``£51.77`` yield ``(51.77, "£")``.
    """
    if not text:
        return None, None
    cleaned = text.replace("\u00c2", "").strip()
    match = _PRICE_RE.search(cleaned)
    if not match:
        return None, None
    symbol_match = _CURRENCY_RE.match(cleaned)
    symbol = symbol_match.group(0) if symbol_match else None
    return float(match.group(1)), symbol or None


def parse_rating(class_list: list[str] | None) -> int | None:
    """Map the ``star-rating Three`` class pair to an integer 1-5."""
    for token in class_list or []:
        if token in RATING_WORDS:
            return RATING_WORDS[token]
    return None


def parse_availability(text: str | None) -> tuple[bool, int | None, str]:
    """Return ``(in_stock, quantity_or_None, normalised_text)``."""
    raw = " ".join((text or "").split())
    in_stock = "in stock" in raw.lower()
    qty_match = _STOCK_RE.search(raw)
    qty = int(qty_match.group(1)) if qty_match else None
    return in_stock, qty, raw or "Unknown"


def parse_listing_page(html: str, page_url: str) -> list[dict]:
    """Extract the summary records and detail URLs from one listing page."""
    soup = make_soup(html)
    articles = soup.select("article.product_pod")
    if not articles:
        raise ParseError("article.product_pod", page_url)

    books: list[dict] = []
    for art in articles:
        link = art.select_one("h3 a")
        if link is None or not link.get("href"):
            raise ParseError("h3 a[href]", page_url)
        price_el = art.select_one("p.price_color")
        if price_el is None:
            raise ParseError("p.price_color", page_url)

        price, currency = parse_price(price_el.get_text(strip=True))
        rating_el = art.select_one("p.star-rating")
        in_stock, qty, avail_text = parse_availability(
            art.select_one("p.availability").get_text(" ")
            if art.select_one("p.availability")
            else None
        )
        thumb = art.select_one("div.image_container img")

        books.append(
            {
                "title": (link.get("title") or link.get_text(strip=True)).strip(),
                "price_incl_tax": price,
                "currency": currency,
                "rating": parse_rating(rating_el.get("class") if rating_el else None),
                "in_stock": in_stock,
                "stock_qty": qty,
                "availability_text": avail_text,
                "image_url": urljoin(page_url, thumb["src"])
                if thumb and thumb.get("src")
                else None,
                "product_url": urljoin(page_url, link["href"]),
                "source_url": page_url,
            }
        )
    return books


def parse_page_count(html: str) -> int | None:
    """Read ``Page 1 of 50`` from the pager, if present."""
    soup = make_soup(html)
    current = soup.select_one("li.current")
    if current is None:
        return None
    match = re.search(r"of\s+(\d+)", current.get_text(" ", strip=True))
    return int(match.group(1)) if match else None


def _product_table(soup: BeautifulSoup) -> dict[str, str]:
    rows = soup.select("table.table-striped tr")
    out: dict[str, str] = {}
    for row in rows:
        head, cell = row.find("th"), row.find("td")
        if head and cell:
            out[head.get_text(strip=True)] = cell.get_text(strip=True)
    return out


def parse_detail_page(html: str, page_url: str) -> dict:
    """Extract category, UPC, tax breakdown, stock count and description."""
    soup = make_soup(html)
    table = _product_table(soup)
    upc = table.get("UPC")
    if not upc:
        raise ParseError("table.table-striped tr th:contains(UPC)", page_url)

    crumbs = [li.get_text(strip=True) for li in soup.select("ul.breadcrumb li")]
    # ["Home", "Books", "<Category>", "<Title>"] - category is the third crumb.
    category = crumbs[2] if len(crumbs) >= 4 else None

    title_el = soup.select_one("div.product_main h1")
    if title_el is None:
        raise ParseError("div.product_main h1", page_url)

    price_incl, currency = parse_price(table.get("Price (incl. tax)"))
    price_excl, _ = parse_price(table.get("Price (excl. tax)"))
    tax, _ = parse_price(table.get("Tax"))
    in_stock, qty, avail_text = parse_availability(table.get("Availability"))

    try:
        review_count = int(table.get("Number of reviews", "") or 0)
    except ValueError:
        review_count = None

    description = None
    desc_header = soup.select_one("#product_description")
    if desc_header is not None:
        para = desc_header.find_next("p")
        if para is not None:
            description = " ".join(para.get_text(" ", strip=True).split())
            if description.endswith("...more"):
                description = description[: -len("...more")].strip()

    rating_el = soup.select_one("div.product_main p.star-rating")
    image = soup.select_one("div.item.active img") or soup.select_one("#product_gallery img")

    return {
        "upc": upc,
        "title": title_el.get_text(strip=True),
        "category": category,
        "price_incl_tax": price_incl,
        "price_excl_tax": price_excl,
        "tax": tax,
        "currency": currency,
        "rating": parse_rating(rating_el.get("class") if rating_el else None),
        "in_stock": in_stock,
        "stock_qty": qty,
        "availability_text": avail_text,
        "review_count": review_count,
        "description": description,
        "image_url": urljoin(page_url, image["src"]) if image and image.get("src") else None,
        "product_url": page_url,
        "source_url": page_url,
    }
