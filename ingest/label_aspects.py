"""Label which aspects each review discusses (battery, noise cancellation, comfort) and how, with Gemini.

Usage:
    uv run python -m ingest.label_aspects --snapshot-id demo-v1 [--limit 20]

Reviews are sent in batches and every batch is saved at once, so a stopped run resumes where it ended.
A review whose labels fail the checks is marked 'failed' and is tried again on the next run.
"""

import argparse
import html
import sys
import time
from collections.abc import Callable
from itertools import batched
from typing import Literal

import psycopg
from google.genai import errors
from pydantic import BaseModel, ValidationError

from backend.config import get_settings
from backend.llm import generate_json
from ingest.chunk_reviews import PARAGRAPH_BREAK
from ingest.db_writer import INSERT_ASPECT, MARK_LABELED

PROMPT_VERSION = "aspects-v1"
BATCH_SIZE = 50
REQUESTS_PER_MINUTE = 5

PROMPT = """You label Amazon reviews of headphones. For every review below, list the aspects it discusses.

Aspects:
- battery: battery life, charging, running out of power
- noise_cancellation: active noise cancelling (ANC), transparency or ambient mode, how well outside noise is blocked
- comfort: fit, clamping force, weight, heat, pain or pressure while wearing

For each aspect a review discusses, give:
- sentiment: "positive" (praise), "negative" (a complaint), "neutral" (mentioned without praise or complaint),
  or "mixed" (both praise and a complaint about this aspect)
- evidence_quote: the shortest sentence or phrase that shows it, copied exactly, character for character,
  from the review's title or text

Rules:
- Leave out aspects the review does not discuss. A review may discuss none of them: return an empty list.
- Use each aspect at most once per review.
- Return one entry for every review, with its id exactly as given.

Reviews:
{reviews}"""


class AspectLabel(BaseModel):
    aspect: Literal["battery", "noise_cancellation", "comfort"]
    sentiment: Literal["positive", "negative", "neutral", "mixed"]
    evidence_quote: str


class ReviewLabels(BaseModel):
    review_id: str
    aspects: list[AspectLabel]


class LabelBatch(BaseModel):
    reviews: list[ReviewLabels]


Label = Callable[[str], LabelBatch]

PENDING = """
SELECT review_id, title, body FROM reviews
WHERE snapshot_id = %s AND label_status <> 'labeled'
ORDER BY review_id
LIMIT %s
"""
OTHER_VERSIONS = """
SELECT DISTINCT label_version FROM reviews
WHERE snapshot_id = %s AND label_status = 'labeled' AND label_version <> %s
"""
MARK_FAILED = """
UPDATE reviews SET label_status = 'failed', label_version = %(label_version)s
WHERE review_id = %(review_id)s
"""
STATUS_COUNTS = "SELECT label_status, count(*) FROM reviews WHERE snapshot_id = %s GROUP BY label_status"


class LabelingError(RuntimeError):
    pass


def plain_text(text: str) -> str:
    return html.unescape(PARAGRAPH_BREAK.sub("\n", text))


def build_prompt(reviews: list[tuple[str, str, str]]) -> str:
    blocks = "\n\n".join(
        f'<review id="{review_id}">\nTitle: {plain_text(title)}\nText: {plain_text(body)}\n</review>'
        for review_id, title, body in reviews
    )
    return PROMPT.format(reviews=blocks)


def checked_aspects(title: str, body: str, labels: ReviewLabels | None) -> list[AspectLabel] | None:
    """The labels, if no aspect repeats and every quote is copied from the review; None otherwise."""
    if labels is None:
        return None
    names = [label.aspect for label in labels.aspects]
    if len(set(names)) != len(names):
        return None
    source = f"{plain_text(title)}\n{plain_text(body)}"
    if any(not label.evidence_quote.strip() or label.evidence_quote not in source for label in labels.aspects):
        return None
    return labels.aspects


def status_counts(conn: psycopg.Connection, snapshot_id: str) -> dict[str, int]:
    return dict(conn.execute(STATUS_COUNTS, (snapshot_id,)).fetchall())


def label_snapshot(conn: psycopg.Connection, snapshot_id: str, label: Label, version: str,
                   limit: int | None = None, sleep: Callable[[float], None] = time.sleep) -> dict[str, int]:
    others = [row[0] for row in conn.execute(OTHER_VERSIONS, (snapshot_id, version))]
    if others:
        raise LabelingError(f"Reviews are already labeled with {others}, not {version}. Versions cannot be mixed.")

    pending = conn.execute(PENDING, (snapshot_id, limit)).fetchall()
    done = 0
    for batch in batched(pending, BATCH_SIZE):
        if done:
            sleep(60 / REQUESTS_PER_MINUTE)
        try:
            reply = {labels.review_id: labels for labels in label(build_prompt(batch)).reviews}
        except ValidationError:
            reply = {}  # unreadable answer: the whole batch is marked failed and retried next run
        with conn.transaction():
            for review_id, title, body in batch:
                params = {"review_id": review_id, "label_version": version}
                aspects = checked_aspects(title, body, reply.get(review_id))
                if aspects is None:
                    conn.execute(MARK_FAILED, params)
                    continue
                for aspect in aspects:
                    conn.execute(INSERT_ASPECT, {**params, **aspect.model_dump()})
                conn.execute(MARK_LABELED, params)
        done += len(batch)
        print(f"  {done}/{len(pending)} processed")
    return status_counts(conn, snapshot_id)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot-id", required=True)
    parser.add_argument("--limit", type=int, help="label at most this many reviews in this run")
    args = parser.parse_args()

    settings = get_settings()
    labeling = settings.model_copy(update={"gemini_model": settings.label_model})
    version = f"{PROMPT_VERSION}/{settings.label_model}"
    stopped = None
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        try:
            label_snapshot(conn, args.snapshot_id, lambda prompt: generate_json(labeling, prompt, LabelBatch),
                           version, args.limit)
        except errors.APIError as error:
            stopped = error
        counts = status_counts(conn, args.snapshot_id)

    print(f"Snapshot {args.snapshot_id} ({version}): {counts}")
    if stopped:
        sys.exit(f"Stopped by Gemini ({stopped.code}): {stopped.message}\nSaved work is kept; run the command again later.")


if __name__ == "__main__":
    main()