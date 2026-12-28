"""Streamlit-facing helpers: caching, session state, theming and charts.

Separated from ``app.py`` so the page file stays a thin composition of views.
"""

from __future__ import annotations

from datetime import datetime, timezone

import altair as alt
import pandas as pd
import streamlit as st

from .config import STALE_AFTER_DAYS, database_url
from .normalize import empty_frame
from .storage import CatalogStore, ensure_seeded

#: Bumped by a refresh to invalidate the cached catalog read.
DATA_VERSION_KEY = "data_version"
REFRESH_LOCK_KEY = "refresh_in_progress"

ACCENT = "#2F6F4E"
ACCENT_SOFT = "#8FBF9F"
NEUTRAL = "#8C8C8C"
#: Colour-blind-safe sequence, legible on light and dark backgrounds.
CATEGORICAL = ["#2F6F4E", "#4C72B0", "#DD8452", "#937860", "#8172B3", "#64B5CD"]

CSS = """
<style>
  .block-container {padding-top: 2.2rem; max-width: 1400px;}
  .kpi-grid {display: grid; gap: .75rem;
             grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));}
  .kpi {border: 1px solid rgba(128,128,128,.28); border-radius: 12px;
        padding: .85rem 1rem; background: rgba(128,128,128,.06);}
  .kpi .label {font-size: .78rem; text-transform: uppercase;
               letter-spacing: .06em; opacity: .75;}
  .kpi .value {font-size: 1.65rem; font-weight: 650; line-height: 1.25;}
  .kpi .sub {font-size: .78rem; opacity: .7;}
  .book-card {border: 1px solid rgba(128,128,128,.28); border-radius: 12px;
              padding: .9rem; height: 100%;}
  .book-card h4 {margin: .2rem 0 .35rem; font-size: 1rem; line-height: 1.35;}
  .pill {display: inline-block; border: 1px solid rgba(128,128,128,.4);
         border-radius: 999px; padding: .1rem .55rem; font-size: .72rem;
         margin-right: .3rem; opacity: .9;}
  a:focus-visible, button:focus-visible, [role="button"]:focus-visible {
      outline: 3px solid #4C72B0; outline-offset: 2px;}
</style>
"""


def inject_css() -> None:
    st.markdown(CSS, unsafe_allow_html=True)


# --------------------------------------------------------------- store/cache
@st.cache_resource(show_spinner=False)
def get_store(url: str) -> CatalogStore:
    """One store (and connection pool) per process, keyed by database URL."""
    store = CatalogStore(url)
    ensure_seeded(store)
    return store


def store() -> CatalogStore:
    return get_store(database_url())


@st.cache_data(show_spinner="Loading catalog…", ttl=3600)
def _load_books(url: str, version: int) -> pd.DataFrame:
    """Cached catalog read. ``version`` is the explicit invalidation handle."""
    return get_store(url).load_books()


def data_version() -> int:
    return int(st.session_state.get(DATA_VERSION_KEY, 0))


def bump_data_version() -> None:
    st.session_state[DATA_VERSION_KEY] = data_version() + 1


def load_catalog() -> pd.DataFrame:
    try:
        return _load_books(database_url(), data_version())
    except Exception as exc:  # pragma: no cover - surfaced in the UI
        st.error(f"Could not read the catalog store: {exc}")
        return empty_frame()


@st.cache_data(show_spinner=False, ttl=600)
def load_runs(url: str, version: int) -> pd.DataFrame:
    return get_store(url).load_runs()


# ------------------------------------------------------------------ fragments
def kpi_row(items: list[tuple[str, str, str]]) -> None:
    """Render accessible KPI cards: ``(label, value, caption)``."""
    cards = "".join(
        f'<div class="kpi"><div class="label">{label}</div>'
        f'<div class="value">{value}</div><div class="sub">{sub}</div></div>'
        for label, value, sub in items
    )
    st.markdown(f'<div class="kpi-grid">{cards}</div>', unsafe_allow_html=True)


def freshness_banner(last_scraped: datetime | None, durable: bool) -> None:
    """Say plainly whether the view is stored data or a fresh scrape."""
    if last_scraped is None:
        st.warning(
            "No collection timestamp on the stored data. "
            "Run a refresh on the **Refresh** tab to record one."
        )
        return
    age = datetime.now(timezone.utc) - last_scraped
    stamp = last_scraped.strftime("%Y-%m-%d %H:%M UTC")
    days = age.days
    label = "today" if days == 0 else f"{days} day{'s' if days != 1 else ''} ago"
    message = f"Showing **stored** data collected **{stamp}** ({label})."
    if days >= STALE_AFTER_DAYS:
        st.warning(f"{message} That is older than {STALE_AFTER_DAYS} days — consider refreshing.")
    else:
        st.caption(message)
    if not durable:
        st.caption(
            "Storage: local SQLite on the app container. On Streamlit Community Cloud "
            "that filesystem is ephemeral, so a refresh lasts only until the app restarts, "
            "after which the committed snapshot is reloaded. Set `DATABASE_URL` in secrets "
            "for durable storage."
        )


SOURCE_CAVEAT = (
    "**About this data.** Every record comes from "
    "[books.toscrape.com](https://books.toscrape.com), a sandbox site published "
    "specifically for practising web scraping. Its 1,000 titles, prices, ratings and "
    "stock counts are **synthetic**. Treat the figures here as an exercise in data "
    "collection and analysis — they say nothing about the real book market."
)


# --------------------------------------------------------------------- charts
def bar_chart(
    data: pd.DataFrame,
    x: str,
    y: str,
    *,
    x_title: str,
    y_title: str,
    tooltip: list[str] | None = None,
    horizontal: bool = False,
    sort: list | str | None = None,
) -> alt.Chart:
    # Keep category/ordinal tick labels upright; Vega rotates them by default
    # as soon as they are short, which makes a 1-5 star axis unreadable.
    label_angle = 0 if x.endswith((":O", ":Q")) else -35
    encode_x = alt.X(x, title=x_title, sort=sort, axis=alt.Axis(labelAngle=label_angle))
    encode_y = alt.Y(y, title=y_title)
    if horizontal:
        encode_x = alt.X(y, title=y_title)
        encode_y = alt.Y(x, title=x_title, sort=sort, axis=alt.Axis(labelAngle=0, labelLimit=180))
    return (
        alt.Chart(data)
        .mark_bar(color=ACCENT, cornerRadius=3)
        .encode(x=encode_x, y=encode_y, tooltip=tooltip or [x, y])
        .properties(height=max(260, 22 * len(data)) if horizontal else 300)
    )


def line_chart(data: pd.DataFrame, x: str, y: str, *, x_title: str, y_title: str) -> alt.Chart:
    return (
        alt.Chart(data)
        .mark_line(point=True, color=ACCENT, strokeWidth=2.5)
        .encode(
            x=alt.X(x, title=x_title, axis=alt.Axis(labelAngle=0)),
            y=alt.Y(y, title=y_title, scale=alt.Scale(zero=False)),
            tooltip=[x, y],
        )
        .properties(height=300)
    )


def chart(spec: alt.Chart, caption: str | None = None) -> None:
    st.altair_chart(spec, use_container_width=True)
    if caption:
        st.caption(caption)


def money(value: float | None, currency: str = "£") -> str:
    return "—" if value is None or pd.isna(value) else f"{currency}{value:,.2f}"


def number(value: float | int | None, suffix: str = "") -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    if isinstance(value, float) and not float(value).is_integer():
        return f"{value:,.1f}{suffix}"
    return f"{int(value):,}{suffix}"


def stars(rating: float | int | None) -> str:
    if rating is None or pd.isna(rating):
        return "Not rated"
    full = int(rating)
    return "★" * full + "☆" * (5 - full)
