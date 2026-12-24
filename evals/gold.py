"""Work out the gold answers of the evaluation questions from the database, without the agent's tools.

    uv run python -m evals.gold              # writes evals/questions/<snapshot>.gold.json; no Gemini calls
    uv run python -m evals.gold --show q03   # prints a few matching passages of a quote question, saves nothing

- Complaint counts come from a query of its own (EXISTS per review), not from get_aspect_stats.
- For quote and no_evidence questions it counts the reviews whose title or body matches the topic keywords,
  so a quote question has something to find and a no_evidence question has nothing.
- For ambiguous and unknown names it records what find_products returns for the name, to confirm the
  questions test what they should.
Only counts and ids are written: review text must not be committed.
"""

import argparse
import json
import re
import sys
from collections import Counter

import psycopg
from psycopg.rows import dict_row

from backend.config import Settings, get_settings
from backend.tools.amazon.aspect_stats import ASPECTS
from backend.tools.amazon.find_products import find_products
from evals.question_set import EXPECTED_STATUS, PRODUCTS, QUESTIONS_DIR, Question, load_questions

MIN_QUOTE_REVIEWS = 3  # a quote question needs at least this many reviews on the topic

GOLD_COUNTS = """
SELECT count(*) AS total_reviews,
       count(*) FILTER (WHERE r.label_status = 'labeled' AND r.label_version = %(label_version)s) AS labeled_reviews,
       count(*) FILTER (WHERE EXISTS (
           SELECT 1 FROM review_aspects a WHERE a.review_id = r.review_id AND a.aspect = %(aspect)s
              AND a.label_version = %(label_version)s)) AS mentioned,
       count(*) FILTER (WHERE EXISTS (
           SELECT 1 FROM review_aspects a WHERE a.review_id = r.review_id AND a.aspect = %(aspect)s
              AND a.sentiment = 'negative' AND a.label_version = %(label_version)s)) AS negative,
       count(*) FILTER (WHERE EXISTS (
           SELECT 1 FROM review_aspects a WHERE a.review_id = r.review_id AND a.aspect = %(aspect)s
              AND a.sentiment = 'mixed' AND a.label_version = %(label_version)s)) AS mixed
FROM reviews r
WHERE r.parent_asin = %(parent_asin)s AND r.snapshot_id = %(snapshot_id)s
"""


def gold_counts(conn: psycopg.Connection, settings: Settings, parent_asin: str, aspect: str) -> dict:
    params = {"parent_asin": parent_asin, "aspect": aspect, "snapshot_id": settings.snapshot_id,
              "label_version": settings.label_version}
    with conn.cursor(row_factory=dict_row) as cursor:
        counts = cursor.execute(GOLD_COUNTS, params).fetchone()
    labeled = counts["labeled_reviews"]
    return {**counts, "complaint_rate": round(counts["negative"] / labeled, 4) if labeled else None}


def keyword_reviews(conn: psycopg.Connection, settings: Settings, pattern: str) -> Counter:
    """How many reviews of each product match the pattern, case ignored, in the title or the body."""
    topic = re.compile(pattern, re.IGNORECASE)
    rows = conn.execute("SELECT parent_asin, title, body FROM reviews WHERE snapshot_id = %s", (settings.snapshot_id,))
    return Counter(parent_asin for parent_asin, title, body in rows if topic.search(f"{title}\n{body}"))


def expected_product(question: Question, counts: dict[str, dict]) -> str:
    rates = {asin: counts[asin]["complaint_rate"] for asin in question.products}
    if None in rates.values() or len(set(rates.values())) == 1:
        raise ValueError(f"{question.id}: the two rates must both exist and differ")
    pick = max if question.asks == "higher" else min
    return pick(rates, key=rates.__getitem__)


def gold_for(conn: psycopg.Connection, settings: Settings, question: Question, counts: dict) -> dict:
    if question.kind in ("rate", "compare"):
        entry = {"counts": {asin: counts[asin][question.aspect] for asin in question.products}}
        if question.kind == "compare":
            entry["expected_product"] = expected_product(question, entry["counts"])
        return entry
    if question.kind in ("quote", "no_evidence"):
        found = keyword_reviews(conn, settings, question.keywords)
        entry = {"keyword_reviews": {asin: found[asin] for asin in question.products}}
        enough = all(n >= MIN_QUOTE_REVIEWS for n in entry["keyword_reviews"].values())
        if question.kind == "quote" and not enough:
            raise ValueError(f"{question.id}: fewer than {MIN_QUOTE_REVIEWS} reviews match {question.keywords!r}")
        if question.kind == "no_evidence" and sum(entry["keyword_reviews"].values()):
            raise ValueError(f"{question.id}: reviews match {question.keywords!r}, so there is evidence")
        return entry
    if question.kind in ("ambiguous", "unknown_product"):
        status = find_products(conn, settings, question.name).status
        if status not in EXPECTED_STATUS[question.kind]:
            raise ValueError(f"{question.id}: find_products returns {status} for {question.name!r}")
        return {"find_products": status}
    return {}  # out_of_scope: correct if the answer gives no rate, nothing to look up


def show_matches(conn: psycopg.Connection, settings: Settings, question: Question, limit: int = 5) -> None:
    """Print the words around the first keyword match of a few reviews, to check by reading that they are on topic."""
    topic = re.compile(question.keywords, re.IGNORECASE)
    rows = conn.execute("SELECT review_id, title, body FROM reviews WHERE snapshot_id = %s AND parent_asin = %s "
                        "ORDER BY review_id", (settings.snapshot_id, question.products[0]))
    shown = 0
    for review_id, title, body in rows:
        text = f"{title}\n{body}"
        match = topic.search(text)
        if match and shown < limit:
            shown += 1
            passage = " ".join(text[max(0, match.start() - 150):match.end() + 150].split())
            print(f"{review_id}: ...{passage}...\n")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Work out the gold answers of the evaluation questions.")
    parser.add_argument("--show", metavar="ID", help="print matching passages of one quote question instead")
    show = parser.parse_args().show
    settings = get_settings()
    questions = load_questions(settings.snapshot_id)
    with psycopg.connect(settings.reader_url, autocommit=True) as conn:
        if show:
            question = next((q for q in questions if q.id == show and q.kind == "quote"), None)
            if question is None:
                sys.exit(f"No quote question {show}.")
            print(f"{question.id}: {question.question}\n")
            show_matches(conn, settings, question)
            return
        counts = {asin: {aspect: gold_counts(conn, settings, asin, aspect) for aspect in ASPECTS}
                  for asin in PRODUCTS}
        try:
            answers = {question.id: gold_for(conn, settings, question, counts) for question in questions}
        except ValueError as error:
            sys.exit(f"Not written: {error}")

    gold = {"snapshot_id": settings.snapshot_id, "label_version": settings.label_version,
            "counts": counts, "questions": answers}
    path = QUESTIONS_DIR / f"{settings.snapshot_id}.gold.json"
    path.write_text(json.dumps(gold, indent=2) + "\n", encoding="utf-8", newline="\n")
    for asin, by_aspect in counts.items():
        for aspect, row in by_aspect.items():
            print(f"{PRODUCTS[asin]:22} {aspect:19} {row['negative']:4} of {row['labeled_reviews']} complain")
    print(f"\nGold answers for {len(answers)} questions: {path}")


if __name__ == "__main__":
    main()
