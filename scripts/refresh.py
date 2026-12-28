#!/usr/bin/env python
"""Headless catalog refresh — the same pipeline the app's Refresh tab runs.

Use it to regenerate the committed seed snapshot, or to populate an external
``DATABASE_URL`` store on a schedule (cron, GitHub Actions) when you do not want
a human clicking a button in the app.

    python scripts/refresh.py --pages 50 --details
    python scripts/refresh.py --pages 50 --details --write-seed
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from booksapp.config import SEED_PATH, TOTAL_LISTING_PAGES, database_url  # noqa: E402
from booksapp.normalize import deduplicate, normalize_records, split_valid  # noqa: E402
from booksapp.scraper import scrape  # noqa: E402
from booksapp.storage import CatalogStore  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", type=int, default=TOTAL_LISTING_PAGES)
    parser.add_argument("--details", action="store_true", help="also fetch product pages")
    parser.add_argument("--write-seed", action="store_true", help=f"rewrite {SEED_PATH.name}")
    parser.add_argument("--no-store", action="store_true", help="skip writing to the database")
    args = parser.parse_args(argv)

    last = [-1]

    def on_progress(event) -> None:
        percent = int(event.fraction * 100)
        if percent != last[0]:
            last[0] = percent
            print(f"\r{percent:3d}%  {event.message:<48}", end="", flush=True)

    result = scrape(pages=args.pages, with_details=args.details, on_progress=on_progress)
    print()

    frame = deduplicate(normalize_records(result.records))
    valid, invalid = split_valid(frame)
    print(
        f"run {result.run_id}: status={result.status} "
        f"found={len(result.records)} valid={len(valid)} invalid={len(invalid)} "
        f"failures={len(result.failures)} in {result.duration_seconds():.0f}s"
    )
    for failure in result.failures[:20]:
        print(f"  FAIL [{failure.stage}] {failure.url}: {failure.reason}")

    if not args.no_store:
        store = CatalogStore(database_url())
        outcome = store.apply_result(result)
        print(f"stored: {outcome['new']} new, {outcome['updated']} updated -> {database_url()}")

    if args.write_seed:
        if result.status == "failed":
            print("refusing to overwrite the seed from a failed run", file=sys.stderr)
            return 1
        SEED_PATH.parent.mkdir(parents=True, exist_ok=True)
        valid.to_csv(SEED_PATH, index=False, compression="gzip")
        print(f"seed written: {SEED_PATH} ({len(valid)} rows)")

    return 0 if result.status != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
