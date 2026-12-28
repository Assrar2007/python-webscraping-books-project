"""Books Catalog & Analytics — Streamlit entry point.

The app never scrapes in order to render. It reads the stored catalog (seeded
from a committed snapshot on a cold start) and only contacts the source when
someone explicitly starts a refresh on the Refresh tab.
"""

from __future__ import annotations

import html
import io
from datetime import datetime, timezone

import pandas as pd
import streamlit as st

from booksapp import __version__
from booksapp.analytics import (
    SORT_OPTIONS,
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
from booksapp.config import STALE_AFTER_DAYS, TOTAL_LISTING_PAGES, is_durable_store
from booksapp.quality import build_report, invalid_rows
from booksapp.scraper import scrape
from booksapp.ui import (
    SOURCE_CAVEAT,
    bar_chart,
    bump_data_version,
    chart,
    data_version,
    freshness_banner,
    inject_css,
    kpi_row,
    line_chart,
    load_catalog,
    load_runs,
    money,
    number,
    stars,
    store,
)

st.set_page_config(
    page_title="Books Catalog & Analytics",
    page_icon="📚",
    layout="wide",
    initial_sidebar_state="expanded",
)
inject_css()

REFRESH_LOCK = "refresh_running"
SAVED_VIEWS = "saved_views"
PAGE_KEY = "catalog_page"


def esc(value) -> str:
    """HTML-escape a cell value for the hand-rolled card markup."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return html.escape(str(value))


# ---------------------------------------------------------------- data load
catalog_store = store()
books = load_catalog()
durable = is_durable_store()
if not books.empty and books["scraped_at"].notna().any():
    last_scraped = books["scraped_at"].max().to_pydatetime()
else:
    last_scraped = None

st.title("📚 Books Catalog & Analytics")
st.caption(
    "A catalog workspace over data collected from books.toscrape.com — "
    f"explore, filter, analyse and refresh. v{__version__}"
)

if books.empty:
    st.error(
        "The catalog is empty. The committed snapshot could not be loaded, so there is "
        "nothing to show yet. Open the **Refresh** tab and run a collection to populate it."
    )

freshness_banner(last_scraped, durable)


# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.header("Filters")
    st.caption("Filters apply to the Catalog and Analysis tabs.")

    search = st.text_input("Search", placeholder="Title, category or description…", key="f_search")
    category_options = (
        sorted(books["category"].dropna().unique().tolist()) if not books.empty else []
    )
    categories = st.multiselect("Category", category_options, key="f_categories")

    ratings = st.multiselect(
        "Rating (stars)", [1, 2, 3, 4, 5], format_func=lambda r: f"{r} ★", key="f_ratings"
    )

    price_series = (
        books["price_incl_tax"].dropna() if not books.empty else pd.Series(dtype="float64")
    )
    if not price_series.empty:
        low, high = float(price_series.min()), float(price_series.max())
        price_range = st.slider(
            "Price incl. tax (£)",
            min_value=round(low, 2),
            max_value=round(high, 2),
            value=(round(low, 2), round(high, 2)),
            step=0.5,
            key="f_price",
        )
    else:
        price_range = None

    availability = st.radio(
        "Availability", ["Any", "In stock", "Out of stock"], horizontal=True, key="f_avail"
    )
    sort_by = st.selectbox("Sort by", list(SORT_OPTIONS), key="f_sort")

    filters = CatalogFilters(
        search=search,
        categories=categories,
        ratings=ratings,
        price_range=price_range,
        availability=availability,
        sort_by=sort_by,
    )

    st.divider()
    st.subheader("Saved views")
    st.caption("Stored for this browser session only — nothing leaves the app.")
    view_name = st.text_input("Name this filter set", key="view_name", placeholder="e.g. Cheap 5★")
    if st.button("Save current filters", width="stretch", disabled=not view_name):
        st.session_state.setdefault(SAVED_VIEWS, {})[view_name] = filters
        st.success(f"Saved “{view_name}”.")
    for name, saved_filters in st.session_state.get(SAVED_VIEWS, {}).items():
        st.caption(f"**{name}** — {saved_filters.describe()}")

filtered = apply_filters(books, filters) if not books.empty else books
view_kpis = kpis(filtered)
all_kpis = kpis(books)

tab_overview, tab_catalog, tab_analysis, tab_quality, tab_refresh, tab_about = st.tabs(
    ["Overview", "Catalog", "Analysis", "Data quality", "Refresh", "About"]
)


# ----------------------------------------------------------------- overview
with tab_overview:
    st.subheader("What this dataset is")
    st.markdown(SOURCE_CAVEAT)

    st.subheader("Headline figures")
    st.caption("Across the whole stored catalog, not the current filters.")
    kpi_row(
        [
            ("Books", number(all_kpis["books"]), "unique titles, one row per book"),
            ("Categories", number(all_kpis["categories"]), "as listed on the source"),
            ("Median price", money(all_kpis["median_price"]), "GBP, incl. tax"),
            ("Mean rating", number(all_kpis["mean_rating"]), "of 5 stars"),
            (
                "In stock",
                "—" if all_kpis["in_stock_pct"] is None else f"{all_kpis['in_stock_pct']:.0f}%",
                "of titles",
            ),
            ("Units in stock", number(all_kpis["total_stock"]), "sum of stock counts"),
        ]
    )

    if filtered is not None and not filtered.empty and len(filtered) != len(books):
        st.caption(
            f"Current filters ({filters.describe()}) select **{len(filtered):,}** of "
            f"{len(books):,} books — median price {money(view_kpis['median_price'])}."
        )

    st.divider()
    left, right = st.columns([3, 2])
    with left:
        st.markdown("##### Books per category")
        overview_categories = category_summary(books)
        if overview_categories.empty:
            st.info("No category data stored. Run a refresh in **detail** mode to collect it.")
        else:
            chart(
                bar_chart(
                    overview_categories.head(15),
                    x="category:N",
                    y="books:Q",
                    x_title="Category",
                    y_title="Books (count)",
                    tooltip=["category", "books", "median_price", "mean_rating"],
                    horizontal=True,
                    sort="-x",
                ),
                "Top 15 categories by number of titles. Category comes from the product "
                "page breadcrumb, so it is only available after a detail-mode refresh.",
            )
    with right:
        st.markdown("##### Rating distribution")
        chart(
            bar_chart(
                rating_distribution(books),
                x="rating:O",
                y="books:Q",
                x_title="Rating (stars)",
                y_title="Books (count)",
                tooltip=["rating", "books"],
            ),
            "Ratings on the source are assigned arbitrarily and are close to uniform — "
            "do not read them as quality signals.",
        )

    st.markdown("##### Collection history")
    runs = load_runs(catalog_store.url, data_version())
    if runs is None or runs.empty:
        st.info(
            "No refresh has been recorded in this store yet — the data shown came from "
            "the committed snapshot."
        )
    else:
        history = runs.head(20).copy()
        history["started_at"] = history["started_at"].dt.strftime("%Y-%m-%d %H:%M UTC")
        st.dataframe(
            history[
                [
                    "started_at",
                    "status",
                    "mode",
                    "pages_requested",
                    "pages_ok",
                    "pages_failed",
                    "books_found",
                    "books_new",
                    "books_updated",
                    "duration_s",
                ]
            ],
            width="stretch",
            hide_index=True,
            column_config={
                "started_at": "Started",
                "status": "Status",
                "mode": "Mode",
                "pages_requested": "Pages asked",
                "pages_ok": "Pages OK",
                "pages_failed": "Pages failed",
                "books_found": "Books found",
                "books_new": "New",
                "books_updated": "Updated",
                "duration_s": st.column_config.NumberColumn("Duration (s)", format="%.1f"),
            },
        )


# ------------------------------------------------------------------ catalog
with tab_catalog:
    st.subheader("Catalog")
    if books.empty:
        st.info("Nothing stored yet. Run a refresh to collect books.")
    elif filtered.empty:
        st.warning(
            f"No books match {filters.describe()}. Widen the filters in the sidebar — "
            "the price slider and the category list are the usual culprits."
        )
    else:
        st.caption(f"**{len(filtered):,}** books match {filters.describe()}.")

        controls = st.columns([1, 1, 2])
        page_size = controls[0].selectbox("Per page", [12, 24, 48, 96], index=1, key="page_size")
        layout = controls[1].radio("View", ["Cards", "Table"], horizontal=True, key="layout")
        _, total_pages = paginate(filtered, 1, page_size)
        page = controls[2].number_input(
            f"Page (1–{total_pages})",
            min_value=1,
            max_value=max(1, total_pages),
            step=1,
            key=PAGE_KEY,
        )
        rows, total_pages = paginate(filtered, int(page), page_size)

        if layout == "Table":
            st.dataframe(
                rows[
                    [
                        "title",
                        "category",
                        "price_incl_tax",
                        "rating",
                        "in_stock",
                        "stock_qty",
                        "review_count",
                        "product_url",
                    ]
                ],
                width="stretch",
                hide_index=True,
                column_config={
                    "title": "Title",
                    "category": "Category",
                    "price_incl_tax": st.column_config.NumberColumn(
                        "Price (£, incl. tax)", format="£%.2f"
                    ),
                    "rating": st.column_config.NumberColumn("Rating (★)", format="%d"),
                    "in_stock": st.column_config.CheckboxColumn("In stock"),
                    "stock_qty": st.column_config.NumberColumn("Units"),
                    "review_count": st.column_config.NumberColumn("Reviews"),
                    "product_url": st.column_config.LinkColumn("Source", display_text="open"),
                },
            )
        else:
            columns = st.columns(4)
            for index, (_, row) in enumerate(rows.iterrows()):
                stock_note = "In stock" if row["in_stock"] else "Out of stock"
                if pd.notna(row["stock_qty"]):
                    stock_note += f" · {int(row['stock_qty'])} units"
                card = (
                    '<div class="book-card">'
                    f"<h4>{esc(row['title'])}</h4>"
                    f'<div><span class="pill">{esc(row["category"]) or "Uncategorised"}</span>'
                    f'<span class="pill">{stars(row["rating"])}</span></div>'
                    '<div style="margin-top:.5rem;font-size:1.15rem;font-weight:600">'
                    f"{money(row['price_incl_tax'])}</div>"
                    f'<div style="opacity:.75;font-size:.8rem">{stock_note}</div>'
                    "</div>"
                )
                with columns[index % 4]:
                    st.markdown(card, unsafe_allow_html=True)
                    with st.expander("Details"):
                        st.write(
                            row["description"] or "_No description was collected for this title._"
                        )
                        provenance = (
                            f"UPC `{row['upc'] or 'not collected'}` · "
                            f"excl. tax {money(row['price_excl_tax'])} · "
                            f"tax {money(row['tax'])}"
                        )
                        if pd.notna(row["scraped_at"]):
                            provenance += f" · collected {row['scraped_at']:%Y-%m-%d %H:%M UTC}"
                        st.caption(provenance)
                        if row["product_url"]:
                            st.markdown(f"[Open on books.toscrape.com]({row['product_url']})")

        st.caption(f"Page {int(page)} of {total_pages}.")

        st.divider()
        st.markdown("##### Export")
        export_cols = st.columns(2)
        export_cols[0].download_button(
            "Download filtered results (CSV)",
            data=filtered.to_csv(index=False).encode("utf-8"),
            file_name=f"books_filtered_{datetime.now(timezone.utc):%Y%m%d_%H%M}.csv",
            mime="text/csv",
            width="stretch",
            help=f"{len(filtered):,} rows, all columns, UTF-8.",
        )
        buffer = io.BytesIO()
        try:
            with pd.ExcelWriter(buffer, engine="xlsxwriter") as writer:
                filtered.drop(columns=["description"]).to_excel(
                    writer, index=False, sheet_name="books"
                )
            export_cols[1].download_button(
                "Download filtered results (Excel)",
                data=buffer.getvalue(),
                file_name=f"books_filtered_{datetime.now(timezone.utc):%Y%m%d_%H%M}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                width="stretch",
                help="Descriptions are omitted to keep the workbook small.",
            )
        except Exception as exc:  # pragma: no cover - optional dependency path
            export_cols[1].caption(f"Excel export unavailable: {exc}")


# ----------------------------------------------------------------- analysis
with tab_analysis:
    st.subheader("Analysis")
    if filtered is None or filtered.empty:
        st.info("No rows in the current selection — adjust the filters to see the analysis.")
    else:
        st.caption(
            f"Every chart below describes the **{len(filtered):,} filtered books**. "
            "Prices are GBP including tax, as published by the source."
        )

        row1 = st.columns(2)
        with row1[0]:
            st.markdown("##### Price distribution")
            chart(
                bar_chart(
                    price_histogram(filtered),
                    x="bucket:N",
                    y="books:Q",
                    x_title="Price band (£, incl. tax)",
                    y_title="Books (count)",
                    tooltip=["bucket", "books"],
                ),
                f"Equal-width bands between {money(view_kpis['min_price'])} and "
                f"{money(view_kpis['max_price'])}.",
            )
        with row1[1]:
            st.markdown("##### Availability")
            chart(
                bar_chart(
                    availability_summary(filtered),
                    x="status:N",
                    y="books:Q",
                    x_title="Stock status",
                    y_title="Books (count)",
                    tooltip=["status", "books"],
                ),
                "The source marks almost everything as in stock, so this is near-constant "
                "by construction rather than a market observation.",
            )

        st.markdown("##### Median price by rating")
        by_rating = price_by_rating(filtered)
        if by_rating.empty:
            st.info("Not enough rated, priced rows in the current selection.")
        else:
            chart(
                line_chart(
                    by_rating,
                    x="rating:O",
                    y="median_price:Q",
                    x_title="Rating (stars)",
                    y_title="Median price (£, incl. tax)",
                ),
                "Median, not mean, so a few expensive titles do not move the line. On this "
                "sandbox dataset ratings and prices are generated independently, so any "
                "slope is noise — the chart demonstrates the comparison, it does not claim "
                "a relationship.",
            )

        st.markdown("##### Category comparison")
        comparison = category_summary(filtered)
        if comparison.empty:
            st.info("No category data in the selection. Collect it with a detail-mode refresh.")
        else:
            st.dataframe(
                comparison,
                width="stretch",
                hide_index=True,
                column_config={
                    "category": "Category",
                    "books": st.column_config.NumberColumn("Books"),
                    "median_price": st.column_config.NumberColumn(
                        "Median price (£)", format="£%.2f"
                    ),
                    "mean_price": st.column_config.NumberColumn("Mean price (£)", format="£%.2f"),
                    "mean_rating": st.column_config.NumberColumn("Mean rating (★)", format="%.2f"),
                    "in_stock_pct": st.column_config.NumberColumn("In stock (%)", format="%.0f%%"),
                },
            )
            st.caption(
                "Categories holding only a handful of titles have unstable medians — "
                "check the Books column before comparing them."
            )


# ------------------------------------------------------------- data quality
with tab_quality:
    st.subheader("Data quality")
    report = build_report(books)
    kpi_row(
        [
            ("Rows stored", number(report.total_rows), "one per product slug"),
            ("Valid", number(report.valid_rows), "pass required-field checks"),
            ("Invalid", number(report.invalid_rows), "missing or out-of-range fields"),
            ("Duplicates", number(report.duplicate_rows), "same book stored twice"),
            ("Stale", number(report.stale_rows), f"older than {report.stale_after_days} days"),
            ("Completeness", f"{report.completeness * 100:.1f}%", "of required cells"),
        ]
    )
    st.caption(
        "Deduplication happens on write: records are upserted on the product URL slug, "
        "which both refresh modes always have, so a repeated refresh updates rows rather "
        "than appending them. A fast listing refresh updates prices, ratings and "
        "availability while keeping the category, stock count and description a previous "
        "detail refresh collected. A non-zero duplicate count would mean the key "
        "constraint had been bypassed."
    )

    st.markdown("##### Missing values by column")
    missing = report.missing_frame()
    if missing.empty:
        st.info("Nothing stored to check.")
    else:
        shown = missing[missing["missing"] > 0]
        if shown.empty:
            st.success("No missing values in any column.")
        else:
            st.dataframe(
                shown,
                width="stretch",
                hide_index=True,
                column_config={
                    "column": "Column",
                    "missing": st.column_config.NumberColumn("Missing rows"),
                    "missing_pct": st.column_config.ProgressColumn(
                        "Missing (%)", format="%.1f%%", min_value=0, max_value=100
                    ),
                    "required": st.column_config.CheckboxColumn("Required"),
                },
            )
        st.caption(
            "`category`, `stock_qty`, `review_count`, `description` and the tax columns "
            "exist only on product detail pages. They are empty for any book collected "
            "in listing-only mode."
        )

    bad = invalid_rows(books)
    if bad is not None and not bad.empty:
        st.markdown("##### Invalid records")
        st.dataframe(
            bad[["issue", "slug", "title", "price_incl_tax", "rating", "product_url"]],
            width="stretch",
            hide_index=True,
        )
    else:
        st.success("No invalid records: every stored row has a key, title, price, rating and URL.")

    if report.newest_scrape is not None:
        st.caption(
            f"Collection timestamps span {report.oldest_scrape:%Y-%m-%d %H:%M UTC} to "
            f"{report.newest_scrape:%Y-%m-%d %H:%M UTC}."
        )


# ------------------------------------------------------------------- refresh
with tab_refresh:
    st.subheader("Refresh the catalog")
    st.markdown(
        "Collecting data is the only thing in this app that contacts the source site. "
        "It never happens automatically as a side effect of a page interaction."
    )

    if not durable:
        st.warning(
            "**This store is ephemeral.** The catalog lives in a SQLite file on the app "
            "container. On Streamlit Community Cloud that file is lost when the app sleeps, "
            "restarts or is redeployed, and the committed snapshot is loaded again. "
            "To keep refreshes, set `DATABASE_URL` in app secrets to a managed database.",
            icon="⚠️",
        )

    settings = st.columns(3)
    pages = settings[0].slider(
        "Listing pages",
        1,
        TOTAL_LISTING_PAGES,
        value=5,
        help=f"{TOTAL_LISTING_PAGES} pages × 20 books = the full 1,000-book catalog.",
    )
    mode = settings[1].radio(
        "Mode",
        ["Detail (complete)", "Listing only (fast)"],
        help=(
            "Detail mode also opens each product page — the only source of UPC, category, "
            "stock counts, reviews and descriptions. It costs one extra request per book. "
            "Listing-only mode refreshes prices, ratings and availability without "
            "discarding detail fields already collected."
        ),
    )
    with_details = mode.startswith("Detail")
    estimated = pages + (pages * 20 if with_details else 0)
    settings[2].metric("Requests this run", f"{estimated:,}")
    settings[2].caption(f"≈ {estimated * 0.3 / 60:.1f} min at the configured request rate.")

    running = bool(st.session_state.get(REFRESH_LOCK, False))
    start = st.button(
        "Start refresh",
        type="primary",
        disabled=running,
        help="Disabled while a refresh is already running in this session.",
    )
    if running:
        st.info("A refresh is already in progress in this session.")

    if start:
        st.session_state[REFRESH_LOCK] = True
        progress = st.progress(0.0, text="Starting…")
        status_box = st.empty()
        try:

            def on_progress(event) -> None:
                progress.progress(
                    event.fraction, text=f"{event.message} ({event.completed}/{event.total})"
                )

            result = scrape(pages=pages, with_details=with_details, on_progress=on_progress)
            outcome = catalog_store.apply_result(result)
            progress.progress(1.0, text="Done")

            if outcome["status"] == "failed":
                status_box.error(
                    f"Refresh failed — no usable records were collected in "
                    f"{result.duration_seconds():.0f}s. Nothing in the store was changed."
                )
            elif outcome["status"] == "partial":
                status_box.warning(
                    f"Partial refresh: **{outcome['new']:,} new**, "
                    f"**{outcome['updated']:,} updated**, {outcome['invalid']:,} rejected as "
                    f"invalid, {len(outcome['failures'])} page(s) failed. "
                    "Every valid record was kept."
                )
            else:
                status_box.success(
                    f"Refresh complete in {result.duration_seconds():.0f}s — "
                    f"**{outcome['new']:,} new** and **{outcome['updated']:,} updated** books "
                    f"from {result.pages_ok}/{result.pages_requested} pages."
                )

            if outcome["failures"]:
                with st.expander(f"Failure detail ({len(outcome['failures'])})"):
                    st.dataframe(
                        pd.DataFrame(outcome["failures"]), width="stretch", hide_index=True
                    )
                    st.caption(
                        "A `ParseError` names the CSS selector that stopped matching — that "
                        "is the signal the source markup changed and `booksapp/parsing.py` "
                        "needs updating."
                    )

            bump_data_version()
            load_runs.clear()
        except Exception as exc:  # pragma: no cover - surfaced in the UI
            status_box.error(f"Refresh aborted: {exc}")
        finally:
            st.session_state[REFRESH_LOCK] = False
        st.caption("Switch tabs or rerun the app to see the refreshed catalog.")

    st.divider()
    st.markdown("##### How collection behaves")
    st.markdown(
        f"""
- **One request at a time**, with a minimum gap between requests and an identifying
  User-Agent. Records older than {STALE_AFTER_DAYS} days are flagged as stale.
- **Retries** apply only to timeouts, connection errors and HTTP 429/500/502/503/504,
  with exponential backoff. A 403 or 404 is reported, never retried or worked around.
- **Idempotent**: records are upserted on the product URL slug, so running the same
  refresh twice updates rows instead of duplicating them — and a listing-only run
  updates a book a detail run collected earlier rather than inserting a second copy.
- **Partial failures are kept**: a page that fails is recorded in the run history and
  shown above; the records that did succeed are still stored.
- **Provenance** is stored per record: `source_url`, `product_url`, `scraped_at`, `run_id`.
- `books.toscrape.com` publishes no `robots.txt` (the path returns 404) and exists
  expressly as a scraping practice target. No access control is bypassed.
"""
    )


# --------------------------------------------------------------------- about
with tab_about:
    st.subheader("About this workspace")
    st.markdown(SOURCE_CAVEAT)
    store_label = (
        "external database (durable)" if durable else "local SQLite (ephemeral on Community Cloud)"
    )
    st.markdown(
        f"""
##### Architecture

| Layer | Module | Responsibility |
| --- | --- | --- |
| Config | `booksapp/config.py` | Streamlit secrets / env settings |
| Fetch | `booksapp/fetcher.py` | pooled session, rate limit, bounded retries |
| Parse | `booksapp/parsing.py` | HTML → dicts, named selector errors |
| Normalise | `booksapp/normalize.py` | typing, validation, deduplication |
| Orchestrate | `booksapp/scraper.py` | run lifecycle, progress, partial failures |
| Store | `booksapp/storage.py` | SQLAlchemy upsert store + run history |
| Report | `booksapp/quality.py` | missing / invalid / duplicate / stale |
| Analyse | `booksapp/analytics.py` | filters, pagination, aggregations |
| Present | `app.py`, `booksapp/ui.py` | this page |

##### Storage

The default store is SQLite at `data/books.db`, seeded on first start from the
snapshot committed at `data/seed/books_seed.csv.gz`. On Streamlit Community Cloud
that file is ephemeral — set `DATABASE_URL` in app secrets for durable refreshes.
Current store: **{store_label}**.

##### Known dataset limitations

- 1,000 synthetic titles; prices, ratings and stock counts are generated, not real.
- Ratings are near-uniform and independent of price — any correlation is noise.
- Almost every title is marked in stock, so availability analysis is near-constant.
- Categories come only from product detail pages; listing-only runs leave them empty.
- Descriptions are truncated by the source itself, so some end mid-sentence.
"""
    )
