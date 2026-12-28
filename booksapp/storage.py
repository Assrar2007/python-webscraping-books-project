"""Catalog persistence.

One SQLAlchemy-backed store serves both deployment shapes:

* ``sqlite:///data/books.db`` (default) — fine locally; on Streamlit Community
  Cloud the container filesystem is **ephemeral**, so a refresh survives only
  until the app restarts or is redeployed.
* any external URL in ``DATABASE_URL`` (e.g. managed Postgres) — durable.

Either way the committed seed snapshot in ``data/seed/`` guarantees the app has
data on a cold start, so the UI never scrapes just to render a page.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from .config import SEED_PATH, STALE_AFTER_DAYS, database_url
from .models import BOOK_COLUMNS, RUN_FAILED, ScrapeResult, utcnow
from .normalize import deduplicate, normalize_records, split_valid

#: Columns only a product detail page supplies. A listing-only refresh leaves
#: them empty, so on update we keep whatever a previous detail run stored
#: instead of overwriting it with NULL.
_DETAIL_ONLY_COLUMNS = (
    "upc",
    "category",
    "price_excl_tax",
    "tax",
    "stock_qty",
    "review_count",
    "description",
)

# Python 3.12 deprecated the implicit sqlite3 datetime adapter; register our own
# so timestamps round-trip as ISO-8601 instead of raising a DeprecationWarning.
sqlite3.register_adapter(datetime, lambda value: value.isoformat(sep=" "))

_BOOKS_DDL = """
CREATE TABLE IF NOT EXISTS books (
    slug              VARCHAR(255) PRIMARY KEY,
    upc               VARCHAR(64),
    title             TEXT,
    category          TEXT,
    price_incl_tax    DOUBLE PRECISION,
    price_excl_tax    DOUBLE PRECISION,
    tax               DOUBLE PRECISION,
    currency          VARCHAR(8),
    rating            INTEGER,
    in_stock          BOOLEAN,
    stock_qty         INTEGER,
    availability_text TEXT,
    review_count      INTEGER,
    description       TEXT,
    image_url         TEXT,
    product_url       TEXT,
    source_url        TEXT,
    scraped_at        TIMESTAMP,
    run_id            VARCHAR(32)
)
"""

_RUNS_DDL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id          VARCHAR(32) PRIMARY KEY,
    started_at      TIMESTAMP,
    finished_at     TIMESTAMP,
    status          VARCHAR(16),
    mode            VARCHAR(16),
    pages_requested INTEGER,
    pages_ok        INTEGER,
    pages_failed    INTEGER,
    books_found     INTEGER,
    books_new       INTEGER,
    books_updated   INTEGER,
    books_invalid   INTEGER,
    duration_s      DOUBLE PRECISION,
    failures        TEXT
)
"""


class CatalogStore:
    """Upsert-on-UPC catalog with a run-history table."""

    def __init__(self, url: str | None = None, engine: Engine | None = None):
        self.url = url or database_url()
        self.engine = engine or create_engine(self.url, future=True)
        self.initialise()

    # ---------------------------------------------------------------- schema
    def initialise(self) -> None:
        with self.engine.begin() as conn:
            conn.execute(text(_BOOKS_DDL))
            conn.execute(text(_RUNS_DDL))

    @property
    def is_durable(self) -> bool:
        return not self.url.startswith("sqlite")

    # ------------------------------------------------------------------ read
    def load_books(self) -> pd.DataFrame:
        try:
            frame = pd.read_sql_query(text("SELECT * FROM books"), self.engine)
        except Exception:
            frame = pd.DataFrame(columns=list(BOOK_COLUMNS))
        return normalize_records(frame)

    def load_runs(self) -> pd.DataFrame:
        try:
            frame = pd.read_sql_query(
                text("SELECT * FROM runs ORDER BY started_at DESC"), self.engine
            )
        except Exception:
            return pd.DataFrame()
        if not frame.empty:
            for column in ("started_at", "finished_at"):
                frame[column] = pd.to_datetime(frame[column], errors="coerce", utc=True)
        return frame

    def count(self) -> int:
        with self.engine.begin() as conn:
            return int(conn.execute(text("SELECT COUNT(*) FROM books")).scalar_one())

    def last_scraped_at(self) -> datetime | None:
        books = self.load_books()
        if books.empty or books["scraped_at"].isna().all():
            return None
        return books["scraped_at"].max().to_pydatetime()

    def is_stale(self, days: int = STALE_AFTER_DAYS) -> bool:
        last = self.last_scraped_at()
        return last is None or last < utcnow() - timedelta(days=days)

    # ----------------------------------------------------------------- write
    def upsert_books(self, frame: pd.DataFrame) -> tuple[int, int]:
        """Insert or update rows keyed by slug. Returns ``(new, updated)``."""
        frame = deduplicate(normalize_records(frame))
        frame = frame[frame["slug"].notna()]
        if frame.empty:
            return 0, 0

        existing = set()
        with self.engine.begin() as conn:
            rows = conn.execute(text("SELECT slug FROM books")).fetchall()
            existing = {row[0] for row in rows}

            payload = frame.where(pd.notna(frame), None).to_dict("records")
            for record in payload:
                record["scraped_at"] = _as_naive_utc(record.get("scraped_at"))
                for key, value in list(record.items()):
                    if hasattr(value, "item"):
                        record[key] = value.item()

            columns = list(BOOK_COLUMNS)
            assignments = ", ".join(
                f"{c} = COALESCE(:{c}, books.{c})" if c in _DETAIL_ONLY_COLUMNS else f"{c} = :{c}"
                for c in columns
                if c != "slug"
            )
            placeholders = ", ".join(f":{c}" for c in columns)
            conn.execute(
                text(
                    f"INSERT INTO books ({', '.join(columns)}) VALUES ({placeholders}) "
                    f"ON CONFLICT (slug) DO UPDATE SET {assignments}"
                ),
                payload,
            )

        keys = set(frame["slug"])
        updated = len(keys & existing)
        return len(keys) - updated, updated

    def record_run(self, result: ScrapeResult, new: int, updated: int, invalid: int) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO runs (run_id, started_at, finished_at, status, mode,"
                    " pages_requested, pages_ok, pages_failed, books_found, books_new,"
                    " books_updated, books_invalid, duration_s, failures)"
                    " VALUES (:run_id, :started_at, :finished_at, :status, :mode,"
                    " :pages_requested, :pages_ok, :pages_failed, :books_found, :books_new,"
                    " :books_updated, :books_invalid, :duration_s, :failures)"
                ),
                {
                    "run_id": result.run_id,
                    "started_at": _as_naive_utc(result.started_at),
                    "finished_at": _as_naive_utc(result.finished_at),
                    "status": result.status,
                    "mode": result.mode,
                    "pages_requested": result.pages_requested,
                    "pages_ok": result.pages_ok,
                    "pages_failed": result.pages_failed,
                    "books_found": len(result.records),
                    "books_new": new,
                    "books_updated": updated,
                    "books_invalid": invalid,
                    "duration_s": result.duration_seconds(),
                    "failures": json.dumps([f.as_dict() for f in result.failures][:50]),
                },
            )

    def apply_result(self, result: ScrapeResult) -> dict[str, Any]:
        """Persist a scrape result: valid rows upserted, run always recorded."""
        frame = normalize_records(result.records)
        valid, invalid = split_valid(frame)
        new, updated = self.upsert_books(valid) if not valid.empty else (0, 0)
        self.record_run(result, new, updated, len(invalid))
        return {
            "status": result.status if not valid.empty else RUN_FAILED,
            "new": new,
            "updated": updated,
            "invalid": len(invalid),
            "found": len(result.records),
            "failures": [f.as_dict() for f in result.failures],
        }

    def clear(self) -> None:
        with self.engine.begin() as conn:
            conn.execute(text("DELETE FROM books"))
            conn.execute(text("DELETE FROM runs"))


def _as_naive_utc(value: Any) -> datetime | None:
    """SQLite cannot store tz-aware datetimes; normalise to naive UTC."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, pd.Timestamp):
        if pd.isna(value):
            return None
        value = value.to_pydatetime()
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value if isinstance(value, datetime) else None


# ------------------------------------------------------------------- seeding
def load_seed() -> pd.DataFrame:
    """Read the committed snapshot shipped with the repository."""
    if not SEED_PATH.exists():
        return normalize_records([])
    return normalize_records(pd.read_csv(SEED_PATH, compression="infer"))


def ensure_seeded(store: CatalogStore) -> bool:
    """Populate an empty store from the committed snapshot. Returns True if seeded."""
    if store.count() > 0:
        return False
    seed = load_seed()
    if seed.empty:
        return False
    store.upsert_books(seed)
    return True
