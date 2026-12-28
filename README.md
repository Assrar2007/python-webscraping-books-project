# Books Catalog & Analytics

A book catalog and analytics workspace built on data collected from
[books.toscrape.com](https://books.toscrape.com). It collects the full 1,000-book
catalog, validates and normalises it, stores it with provenance, and presents it as a
Streamlit app with search, multi-filtering, pagination, book detail views, visual
analysis, data-quality reporting and CSV/Excel export.

**Live app:** https://python-webscraping-books-project-5t32qcpesvr7atve3nv4th.streamlit.app/

> **About the data.** books.toscrape.com is a sandbox site published specifically for
> practising web scraping. Its titles, prices, ratings and stock counts are
> **synthetic**. Everything in this app is an exercise in data collection and analysis;
> none of it describes the real book market. See
> [Known dataset limitations](#known-dataset-limitations).

---

## Contents

- [What it does](#what-it-does)
- [Architecture](#architecture)
- [Data model](#data-model)
- [Setup](#setup)
- [Configuration](#configuration)
- [Refreshing the data](#refreshing-the-data)
- [Storage behaviour](#storage-behaviour)
- [Deployment](#deployment)
- [Scraping policy](#scraping-policy)
- [Tests and checks](#tests-and-checks)
- [Known dataset limitations](#known-dataset-limitations)

---

## What it does

**Overview** — headline KPIs (books, categories, median price, mean rating, stock),
books per category, rating distribution, and the full history of collection runs.

**Catalog** — free-text search across title, category and description; filters for
category, rating, price range and availability; eight sort orders; pagination with a
card or table layout; a per-book detail view with description, tax breakdown, UPC and
collection timestamp; CSV and Excel export of the **filtered** result set.

**Analysis** — price distribution, availability breakdown, median price by rating, and a
per-category comparison table. Every chart has labelled units and a caption saying what
it does and does not show.

**Data quality** — rows stored, valid, invalid, duplicate and stale counts; required-cell
completeness; missing values per column; and the specific reason each invalid row failed.

**Refresh** — an explicit, opt-in collection run with a live progress bar, request-count
estimate, success/partial/failure reporting, per-page failure detail, and a guard against
starting a second run while one is in flight.

The app **never scrapes to render a page.** Viewing stored data and collecting new data
are separate actions.

---

## Architecture

Each layer is importable and testable on its own; only `app.py` and `booksapp/ui.py`
import Streamlit.

| Layer | Module | Responsibility |
| --- | --- | --- |
| Config | `booksapp/config.py` | Settings from Streamlit secrets → env → defaults |
| Fetch | `booksapp/fetcher.py` | Pooled session, rate limiting, bounded retries, encoding fix |
| Parse | `booksapp/parsing.py` | HTML → dicts; raises `ParseError` naming the failed selector |
| Normalise | `booksapp/normalize.py` | Typing, validation, deduplication |
| Orchestrate | `booksapp/scraper.py` | Run lifecycle, progress events, partial-failure collection |
| Store | `booksapp/storage.py` | SQLAlchemy upsert store + run history + seeding |
| Report | `booksapp/quality.py` | Missing / invalid / duplicate / stale reporting |
| Analyse | `booksapp/analytics.py` | Filters, sorting, pagination, aggregations |
| Present | `app.py`, `booksapp/ui.py` | Streamlit page, caching, theming, charts |
| Headless | `scripts/refresh.py` | The same pipeline from the command line or CI |

```
books.toscrape.com
        |  fetcher (rate-limited, retrying)
        v
    parsing  --ParseError-->  reported per page, the run continues
        |
        v
   normalize (typing, validation, dedup)
        |
        v
    storage  --upsert on slug-->  books + runs tables
        |
        v
 analytics / quality  -->  app.py (Streamlit)
```

### Why the slug is the primary key

The UPC is the obvious natural key, but it only exists on **product detail pages**. A
listing-only refresh has no UPC, so keying on it means a fast listing run inserts a
second copy of every book a detail run already collected. The product URL slug
(`a-light-in-the-attic_1000`) is present in **both** modes, so it is the key; the UPC is
stored as an ordinary column.

Updates are partial: columns a listing page supplies (price, rating, availability,
timestamp) are always overwritten, while detail-only columns (UPC, category, stock count,
review count, description, tax breakdown) use `COALESCE` and keep the stored value when
the incoming record has none. A cheap listing refresh therefore updates prices without
destroying previously collected detail.

### Efficiency

- The catalog is read once per process and cached with `st.cache_data`, invalidated by an
  explicit version counter that a refresh bumps — no TTL guesswork, no stale reads.
- The store and its connection pool are a single `st.cache_resource` per process.
- Aggregations are pure pandas over the cached frame; filtering, sorting and pagination
  do not re-read the database.
- Scraping is never triggered by a rerun, so interacting with a filter costs no requests.

---

## Data model

`books` — one row per book, keyed on `slug`:

| Column | Type | Source | Notes |
| --- | --- | --- | --- |
| `slug` | text | both | primary key, from the product URL |
| `upc` | text | detail | the source's own identifier |
| `title` | text | both | |
| `category` | text | detail | from the breadcrumb |
| `price_incl_tax`, `price_excl_tax`, `tax` | float | detail | listing mode fills only `price_incl_tax` |
| `currency` | text | both | always `£` on this source |
| `rating` | int | both | 1–5 |
| `in_stock` | bool | both | |
| `stock_qty` | int | detail | units available |
| `availability_text` | text | both | raw string, kept verbatim |
| `review_count` | int | detail | always `0` on this source |
| `description` | text | detail | truncated by the source |
| `image_url`, `product_url`, `source_url` | text | both | **provenance** |
| `scraped_at` | timestamp (UTC) | both | **provenance** |
| `run_id` | text | both | **provenance**, links to `runs` |

`runs` — one row per collection run: `run_id`, start/finish, `status`
(`success`/`partial`/`failed`), `mode`, pages requested/ok/failed, books
found/new/updated/invalid, duration, and a JSON list of per-page failures.

A record is **valid** only with a non-null `slug`, `title`, `price_incl_tax`, `rating`,
`product_url` and `scraped_at`, a non-negative price and a rating in 0–5. Invalid records
are counted and shown, never silently stored.

---

## Setup

Requires Python 3.10 or newer.

```bash
git clone https://github.com/Assrar2007/python-webscraping-books-project
cd python-webscraping-books-project

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

pip install -r requirements.txt  # or requirements-dev.txt to run the tests
streamlit run app.py
```

The app opens with the full 1,000-book catalog already loaded from the committed
snapshot — no scraping is needed to get started.

---

## Configuration

Every setting is optional and resolved **Streamlit secrets → environment variable →
default**. Copy `.streamlit/secrets.toml.example` to `.streamlit/secrets.toml`
(git-ignored) or paste the values into the Streamlit Cloud *Secrets* box. No credential is
ever committed.

| Setting | Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | local SQLite | SQLAlchemy URL for durable storage |
| `SCRAPE_MIN_INTERVAL` | `0.25` | Minimum seconds between requests |
| `SCRAPE_TIMEOUT` | `15` | Per-request timeout, seconds |
| `SCRAPE_MAX_RETRIES` | `3` | Retries for transient failures |
| `SCRAPE_BACKOFF` | `0.8` | Exponential backoff factor |
| `SCRAPE_USER_AGENT` | identifying UA | Sent on every request |
| `STALE_AFTER_DAYS` | `7` | Age at which records are flagged stale |

---

## Refreshing the data

**In the app** — the *Refresh* tab. Choose how many listing pages (1–50) and the mode:

| Mode | Requests for the full catalog | Collects |
| --- | --- | --- |
| Listing only (fast) | 50 | title, price incl. tax, rating, in-stock flag, URLs |
| Detail (complete) | 1,050 | the above plus UPC, category, stock count, reviews, description, tax breakdown |

A full detail run takes roughly five minutes at the default request rate. Progress, the
outcome and any per-page failures are shown as it goes, and the run is written to the
history table either way.

**Headless** — the same pipeline, for cron or CI:

```bash
python scripts/refresh.py --pages 50 --details               # refresh the store
python scripts/refresh.py --pages 50 --details --write-seed  # also rewrite the snapshot
python scripts/refresh.py --pages 5 --no-store               # dry run, nothing written
```

It exits non-zero on a failed run and refuses to overwrite the snapshot from one.

---

## Storage behaviour

**This matters on Streamlit Community Cloud. Read it before trusting a refresh.**

| Where | Store | Durable? |
| --- | --- | --- |
| Local machine | `data/books.db` (SQLite) | Yes, until you delete it |
| Streamlit Community Cloud, no `DATABASE_URL` | `data/books.db` on the container | **No** |
| Any host, `DATABASE_URL` set | that database | Yes |

Streamlit Community Cloud gives each app an **ephemeral container filesystem**. When the
app sleeps after inactivity, restarts, or is redeployed, anything written to disk is gone.
A refresh there is real and does work, but it lasts only for the life of that container;
after a restart the app re-seeds from the committed snapshot.

Two consequences, both handled:

1. **The app is never empty.** `data/seed/books_seed.csv.gz` (~590 KB) holds the full
   validated 1,000-book catalog and is committed. An empty store is seeded from it on
   first start, so a cold container shows real data immediately.
2. **The app says so.** The Refresh tab warns that the store is ephemeral, and the
   freshness banner states that the figures come from stored data and when it was collected.

To make refreshes durable, point `DATABASE_URL` at a managed database — any SQLAlchemy URL
works, e.g. `postgresql+psycopg://user:password@host:5432/dbname` (add `psycopg[binary]`
to `requirements.txt`). The schema is created automatically on first connect. With that
set, the app reports the store as durable and drops the warning.

---

## Deployment

The existing Streamlit Community Cloud deployment keeps working unchanged — same repo,
same entry point (`app.py`), same `requirements.txt`. No deployment change is required.

1. Push to `main`, or point the app at this branch in the Streamlit Cloud dashboard.
2. Streamlit Cloud installs `requirements.txt` and runs `app.py`.
3. Optionally add `DATABASE_URL` under *Settings → Secrets* for durable storage.

`.streamlit/config.toml` sets the theme and disables usage-stat gathering; it is committed.
`.streamlit/secrets.toml` is git-ignored and must never be committed.

---

## Scraping policy

- **`robots.txt`**: books.toscrape.com serves `404` for `/robots.txt` — it publishes no
  crawl directives. The site exists expressly as a scraping practice target.
- **Identification**: every request carries a descriptive User-Agent naming this project.
- **Rate**: one request at a time with a configurable minimum interval (default 0.25 s).
- **Timeouts**: every request is bounded (default 15 s).
- **Retries**: only timeouts, connection errors and HTTP 429/500/502/503/504, with
  exponential backoff. **A 403 or 404 is reported, never retried** — no access control,
  rate limit or bot protection is worked around.
- **Partial failures** never discard good data: failed pages are recorded and surfaced,
  and every record that was collected is still stored.
- **Markup changes** surface as a `ParseError` naming the exact CSS selector that stopped
  matching, so a redesign on the source produces an actionable message instead of silently
  empty columns.
- **Encoding**: the source serves UTF-8 without declaring a charset in its `Content-Type`
  header, which makes `requests` decode as latin-1 and produce `Â£51.77`. The fetcher
  detects and corrects this, and the price parser tolerates the mojibake form anyway.

---

## Tests and checks

```bash
pip install -r requirements-dev.txt
pytest
ruff check .
ruff format --check .
```

146 tests, none of which touch the network: the HTTP layer is driven by a fake session and
parsing runs against saved copies of the real markup in `tests/fixtures/`. Coverage
includes price/rating/availability parsing and its mojibake cases, listing and detail
extraction, `ParseError` on changed markup, type coercion and validation rules,
deduplication and idempotency, the retry/no-retry policy per status code, rate limiting,
partial-failure handling, progress reporting, upsert semantics including the
listing-vs-detail interaction, run history, seeding, freshness, and every filter, sort,
pagination and aggregation behaviour behind the UI.

---

## Known dataset limitations

- **The data is synthetic.** 1,000 generated titles with generated prices, ratings and
  stock counts. It is not a sample of any real market, and nothing here should be read as
  a finding about books, publishing or pricing.
- **Ratings are near-uniform and independent of price.** Any apparent correlation between
  rating and price is noise. The "median price by rating" chart says so in its caption.
- **Everything is in stock.** All 1,000 books are marked available, so the availability
  analysis is near-constant by construction.
- **Some category names are not genres.** The source's own 50 categories include
  `Default`, `Add a comment`, `Novels` and `Historical` alongside real genres; `Default`
  alone holds 152 books. These are extracted faithfully — it is not a parsing bug.
- **Descriptions are truncated by the source** and some end mid-sentence; two books have
  none at all.
- **`review_count` is always 0** and `tax` is always `£0.00` across the whole catalog, so
  neither supports any analysis.
- **Prices are listing prices only** — no history, no discounts, no currency other than GBP.
- **Listing-only runs leave detail fields empty** for books never collected in detail mode.

---

## Licence

The code is provided as-is for learning purposes. The scraped content belongs to
books.toscrape.com, which publishes it for exactly this use.
