"""Check a sample of Gemini's aspect labels by hand.

Usage:
    uv run python -m evals.review_labels

Shows 30 labeled reviews one at a time, with their labels and quotes, and asks whether the labels are right.
Every answer is saved at once, so you can stop with Ctrl+C and run the command again to continue.
Only review ids, labels and your verdicts are saved, never review text.
"""

import json
import sys
from pathlib import Path

import psycopg

from backend.config import get_settings
from ingest.label_aspects import PROMPT_VERSION, plain_text

RESULTS_DIR = Path(__file__).parent / "results"
SAMPLE_SIZE = 30
SPLIT_CASES = 5  # reviews that praise one aspect and criticize another
NO_ASPECT_CASES = 5  # reviews where Gemini found none of the three aspects

CANDIDATES = """
SELECT r.review_id,
       count(a.aspect) AS aspects,
       coalesce(bool_or(a.sentiment = 'positive') AND bool_or(a.sentiment IN ('negative', 'mixed')), false) AS split
FROM reviews r
LEFT JOIN review_aspects a ON a.review_id = r.review_id AND a.label_version = r.label_version
WHERE r.snapshot_id = %s AND r.label_status = 'labeled' AND r.label_version = %s
GROUP BY r.review_id
ORDER BY md5(r.review_id)
"""
REVIEW = "SELECT rating, title, body FROM reviews WHERE review_id = %s"
LABELS = """
SELECT aspect, sentiment, evidence_quote FROM review_aspects
WHERE review_id = %s AND label_version = %s
ORDER BY aspect
"""


def pick_sample(candidates: list[tuple[str, int, bool]]) -> list[str]:
    """A few split reviews and a few with no aspect first, then the rest in a fixed pseudo-random order."""
    split = [review_id for review_id, _, is_split in candidates if is_split][:SPLIT_CASES]
    none = [review_id for review_id, aspects, _ in candidates if aspects == 0 and review_id not in split]
    none = none[:NO_ASPECT_CASES]
    rest = [review_id for review_id, _, _ in candidates if review_id not in split + none]
    return (split + none + rest)[:SAMPLE_SIZE]


def entry(review_id: str, labels: list[tuple[str, str, str]], verdict: str, note: str) -> dict:
    """What is saved for one review: no review text and no quotes."""
    return {
        "review_id": review_id,
        "labels": [{"aspect": aspect, "sentiment": sentiment} for aspect, sentiment, _ in labels],
        "verdict": verdict,
        "note": note,
    }


def summarize(entries: list[dict]) -> dict:
    correct = sum(item["verdict"] == "correct" for item in entries)
    return {"reviewed": len(entries), "correct": correct,
            "accuracy": round(correct / len(entries), 3) if entries else None}


def show(position: str, review_id: str, rating: int, title: str, body: str, labels: list[tuple[str, str, str]]) -> None:
    print(f"\n{'=' * 80}\n{position}  {review_id}  {rating} stars\nTitle: {plain_text(title)}\n\n{plain_text(body)}\n")
    print("Labels:")
    for aspect, sentiment, quote in labels:
        print(f"  - {aspect}: {sentiment}  <- \"{quote}\"")
    if not labels:
        print("  (none: no battery, noise cancellation or comfort talk found)")


def ask() -> tuple[str, str]:
    answer = ""
    while answer not in ("y", "n"):
        answer = input("\nAre all labels right (nothing missing, right sentiment)? [y/n]: ").strip().lower()
    if answer == "y":
        return "correct", ""
    return "wrong", input("What is wrong? e.g. 'comfort should be mixed' (no review text): ").strip()


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    settings = get_settings()
    version = f"{PROMPT_VERSION}/{settings.label_model}"
    path = RESULTS_DIR / f"label_review_{PROMPT_VERSION}.json"

    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        if path.exists():
            report = json.loads(path.read_text(encoding="utf-8"))
        else:
            sample = pick_sample(conn.execute(CANDIDATES, (settings.snapshot_id, version)).fetchall())
            report = {"label_version": version, "snapshot_id": settings.snapshot_id, "sample": sample, "entries": []}
        done = {item["review_id"] for item in report["entries"]}

        for number, review_id in enumerate(report["sample"], start=1):
            if review_id in done:
                continue
            rating, title, body = conn.execute(REVIEW, (review_id,)).fetchone()
            labels = conn.execute(LABELS, (review_id, version)).fetchall()
            show(f"{number}/{len(report['sample'])}", review_id, rating, title, body, labels)
            report["entries"].append(entry(review_id, labels, *ask()))
            report["summary"] = summarize(report["entries"])
            RESULTS_DIR.mkdir(exist_ok=True)
            path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")

    print(f"\nDone: {summarize(report['entries'])}\nSaved {path}")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped. Your answers so far are saved; run the command again to continue.")