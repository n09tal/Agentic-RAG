"""Print complaint rates for both demo products and all three aspects, straight from SQL.

Usage:
    uv run python -m evals.aspect_rates          # print the table
    uv run python -m evals.aspect_rates --save   # also save it (every review must be labeled)
"""

import argparse
import json
import sys
from pathlib import Path

import psycopg

from backend.config import get_settings
from backend.tools.amazon.aspect_stats import ASPECTS, AspectStats, aspect_stats
from ingest.demo_products import DEMO_PRODUCTS

RESULTS_DIR = Path(__file__).parent / "results"


def percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def line(row: AspectStats) -> str:
    return (
        f"{DEMO_PRODUCTS[row.parent_asin]:<31} {row.aspect:<19}"
        f" complaints {row.negative:>3}/{row.labeled_reviews:<4} = {percent(row.complaint_rate):>6}"
        f" | among mentions {row.negative:>3}/{row.mentioned:<4} = {percent(row.complaint_rate_among_mentions):>6}"
        f" | mixed {row.mixed:>3} | labeled {row.labeled_reviews}/{row.total_reviews} ({row.status})"
    )


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()

    settings = get_settings()
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        rows = [aspect_stats(conn, settings, asin, aspect) for asin in DEMO_PRODUCTS for aspect in ASPECTS]

    print(f"Snapshot {settings.snapshot_id}, labels {settings.label_version}\n")
    for row in rows:
        print(line(row))

    if args.save:
        if any(row.status != "ok" for row in rows):
            sys.exit("\nNot saving: some reviews are not labeled yet. Run ingest.label_aspects first.")
        RESULTS_DIR.mkdir(exist_ok=True)
        path = RESULTS_DIR / f"aspect_rates_{settings.snapshot_id}.json"
        report = {"snapshot_id": settings.snapshot_id, "label_version": settings.label_version,
                  "rates": [row.model_dump() for row in rows]}
        path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"\nSaved {path}")


if __name__ == "__main__":
    main()
