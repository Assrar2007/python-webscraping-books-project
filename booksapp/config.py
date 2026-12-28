"""Runtime configuration for the Books Catalog & Analytics workspace.

Values come from (in order of precedence):

1. Streamlit secrets (``.streamlit/secrets.toml`` or the Streamlit Cloud UI)
2. Environment variables
3. The defaults below

Nothing here ever contains a credential literal. ``DATABASE_URL`` is the only
secret-shaped setting and must be supplied through secrets/env.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_ROOT.parent
DATA_DIR = PROJECT_ROOT / "data"
SEED_PATH = DATA_DIR / "seed" / "books_seed.csv.gz"

BASE_URL = "https://books.toscrape.com/"
CATALOGUE_URL = BASE_URL + "catalogue/"

#: Total number of listing pages the source publishes (1000 books / 20 per page).
TOTAL_LISTING_PAGES = 50
BOOKS_PER_PAGE = 20

USER_AGENT = (
    "books-catalog-workspace/2.0 (+https://github.com/Assrar2007/"
    "python-webscraping-books-project) python-requests"
)


def _secret(name: str) -> str | None:
    """Read ``name`` from Streamlit secrets without requiring Streamlit."""
    try:  # pragma: no cover - depends on Streamlit runtime presence
        import streamlit as st

        value = st.secrets.get(name)  # type: ignore[union-attr]
    except Exception:
        return None
    return str(value) if value is not None else None


def setting(name: str, default: str | None = None) -> str | None:
    """Resolve a setting from Streamlit secrets, then env, then ``default``."""
    return _secret(name) or os.environ.get(name) or default


def _float(name: str, default: float) -> float:
    try:
        return float(setting(name) or default)
    except (TypeError, ValueError):
        return default


def _int(name: str, default: int) -> int:
    try:
        return int(setting(name) or default)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class FetchConfig:
    """Politeness and resilience knobs for the HTTP layer."""

    timeout: float = 15.0
    max_retries: int = 3
    backoff_factor: float = 0.8
    #: Minimum seconds between the *start* of two requests (rate limiting).
    min_interval: float = 0.25
    user_agent: str = USER_AGENT


def fetch_config() -> FetchConfig:
    return FetchConfig(
        timeout=_float("SCRAPE_TIMEOUT", 15.0),
        max_retries=_int("SCRAPE_MAX_RETRIES", 3),
        backoff_factor=_float("SCRAPE_BACKOFF", 0.8),
        min_interval=_float("SCRAPE_MIN_INTERVAL", 0.25),
        user_agent=setting("SCRAPE_USER_AGENT", USER_AGENT) or USER_AGENT,
    )


def database_url() -> str:
    """SQLAlchemy URL for the catalog store.

    Defaults to a local SQLite file. On Streamlit Community Cloud that file
    lives on ephemeral container storage — set ``DATABASE_URL`` in secrets to a
    managed Postgres instance for durable refreshes. See the README.
    """
    configured = setting("DATABASE_URL")
    if configured:
        return configured
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{(DATA_DIR / 'books.db').as_posix()}"


def is_durable_store() -> bool:
    """True when an external (non-SQLite-file) database has been configured."""
    return not database_url().startswith("sqlite")


#: Records older than this are surfaced as "stale" in the data-quality report.
STALE_AFTER_DAYS = _int("STALE_AFTER_DAYS", 7)
