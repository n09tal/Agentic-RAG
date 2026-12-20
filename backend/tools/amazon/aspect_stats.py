"""Count, for one product and one aspect, how many reviews mention it and how many complain.

Every rate the agent reports comes from these SQL counts, never from a handful of search results.
Counts are per review (deduplicated by review_id) and use one fixed snapshot and label version.
"""

from typing import Literal, get_args

import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel

from backend.config import Settings

Aspect = Literal["battery", "noise_cancellation", "comfort"]
ASPECTS = get_args(Aspect)

COUNTS = """
SELECT count(DISTINCT r.review_id) AS total_reviews,
       count(DISTINCT r.review_id) FILTER (
           WHERE r.label_status = 'labeled' AND r.label_version = %(label_version)s
       ) AS labeled_reviews,
       count(DISTINCT a.review_id) AS mentioned,
       count(DISTINCT a.review_id) FILTER (WHERE a.sentiment = 'negative') AS negative,
       count(DISTINCT a.review_id) FILTER (WHERE a.sentiment = 'mixed') AS mixed,
       count(DISTINCT a.review_id) FILTER (WHERE a.sentiment = 'positive') AS positive,
       count(DISTINCT a.review_id) FILTER (WHERE a.sentiment = 'neutral') AS neutral
FROM reviews r
LEFT JOIN review_aspects a
       ON a.review_id = r.review_id
      AND a.aspect = %(aspect)s
      AND a.label_version = %(label_version)s
      AND r.label_status = 'labeled'
      AND r.label_version = %(label_version)s
WHERE r.parent_asin = %(parent_asin)s
  AND r.snapshot_id = %(snapshot_id)s
"""


class AspectStats(BaseModel):
    parent_asin: str
    aspect: str
    snapshot_id: str
    label_version: str
    total_reviews: int
    labeled_reviews: int
    mentioned: int
    negative: int
    mixed: int
    positive: int
    neutral: int
    complaint_rate: float | None
    complaint_rate_among_mentions: float | None
    status: Literal["ok", "partial_coverage", "insufficient_data"]


def rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def aspect_stats(conn: psycopg.Connection, settings: Settings, parent_asin: str, aspect: str) -> AspectStats:
    if aspect not in ASPECTS:
        raise ValueError(f"aspect must be one of {', '.join(ASPECTS)}")
    params = {"parent_asin": parent_asin, "aspect": aspect, "snapshot_id": settings.snapshot_id,
              "label_version": settings.label_version}
    with conn.cursor(row_factory=dict_row) as cursor:
        counts = cursor.execute(COUNTS, params).fetchone()

    if counts["labeled_reviews"] == 0:
        status = "insufficient_data"
    elif counts["labeled_reviews"] < counts["total_reviews"]:
        status = "partial_coverage"
    else:
        status = "ok"
    return AspectStats(
        **params,
        **counts,
        complaint_rate=rate(counts["negative"], counts["labeled_reviews"]),
        complaint_rate_among_mentions=rate(counts["negative"], counts["mentioned"]),
        status=status,
    )
