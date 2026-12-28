"""Data-quality reporting: missing, duplicate, invalid and stale records."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

import pandas as pd

from .config import STALE_AFTER_DAYS
from .models import BOOK_COLUMNS, REQUIRED_COLUMNS, utcnow
from .normalize import duplicate_count, invalid_mask


@dataclass
class QualityReport:
    total_rows: int = 0
    valid_rows: int = 0
    invalid_rows: int = 0
    duplicate_rows: int = 0
    stale_rows: int = 0
    missing_by_column: dict[str, int] = field(default_factory=dict)
    newest_scrape: pd.Timestamp | None = None
    oldest_scrape: pd.Timestamp | None = None
    stale_after_days: int = STALE_AFTER_DAYS

    @property
    def completeness(self) -> float:
        """Share of required cells that are populated, 0.0-1.0."""
        cells = self.total_rows * len(REQUIRED_COLUMNS)
        if cells == 0:
            return 0.0
        missing = sum(self.missing_by_column.get(c, 0) for c in REQUIRED_COLUMNS)
        return max(0.0, 1 - missing / cells)

    def missing_frame(self) -> pd.DataFrame:
        rows = [
            {
                "column": column,
                "missing": count,
                "missing_pct": (count / self.total_rows * 100) if self.total_rows else 0.0,
                "required": column in REQUIRED_COLUMNS,
            }
            for column, count in sorted(self.missing_by_column.items(), key=lambda kv: -kv[1])
        ]
        return pd.DataFrame(rows, columns=["column", "missing", "missing_pct", "required"])


def build_report(frame: pd.DataFrame, stale_after_days: int = STALE_AFTER_DAYS) -> QualityReport:
    report = QualityReport(stale_after_days=stale_after_days)
    if frame is None or frame.empty:
        report.missing_by_column = dict.fromkeys(BOOK_COLUMNS, 0)
        return report

    report.total_rows = len(frame)
    report.missing_by_column = {
        column: int(frame[column].isna().sum()) for column in BOOK_COLUMNS if column in frame
    }
    mask = invalid_mask(frame)
    report.invalid_rows = int(mask.sum())
    report.valid_rows = report.total_rows - report.invalid_rows
    report.duplicate_rows = duplicate_count(frame)

    scraped = frame["scraped_at"].dropna()
    if not scraped.empty:
        report.newest_scrape = scraped.max()
        report.oldest_scrape = scraped.min()
        cutoff = utcnow() - timedelta(days=stale_after_days)
        report.stale_rows = int((scraped < cutoff).sum())
    else:
        report.stale_rows = report.total_rows
    return report


def invalid_rows(frame: pd.DataFrame) -> pd.DataFrame:
    """Invalid rows annotated with the reason they failed validation."""
    if frame is None or frame.empty:
        return frame
    bad = frame.loc[invalid_mask(frame)].copy()
    if bad.empty:
        return bad
    reasons = []
    for _, row in bad.iterrows():
        why = [f"missing {c}" for c in REQUIRED_COLUMNS if pd.isna(row.get(c))]
        if pd.notna(row.get("price_incl_tax")) and row["price_incl_tax"] < 0:
            why.append("negative price")
        if pd.notna(row.get("rating")) and row["rating"] not in (0, 1, 2, 3, 4, 5):
            why.append("rating out of range")
        reasons.append("; ".join(why) or "failed validation")
    bad.insert(0, "issue", reasons)
    return bad.reset_index(drop=True)
