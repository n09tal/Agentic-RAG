"""Ask plain RAG one question it should answer and one it should not, and save both runs.

Usage:
    uv run python -m evals.plain_rag_examples
"""

import json
import sys

import psycopg

from backend.config import get_settings
from backend.plain_rag import Answer, answer_question
from evals.exact_search import RESULTS_DIR

PARENT_ASIN = "B0B95V4ZBW"  # Sennheiser Momentum 4 Wireless
EXAMPLES = [
    ("answered", "Do these headphones feel too tight after a while?"),
    ("not_enough_evidence", "How good is the camera?"),
]


def run_entry(expected: str, question: str, parent_asin: str, answer: Answer) -> dict:
    """Keep ids, scores and settings only: review text must not be committed."""
    return {
        "question": question,
        "parent_asin": parent_asin,
        "expected": expected,
        "status": "answered" if answer.cited_review_ids else "not_enough_evidence",
        "cited_review_ids": answer.cited_review_ids,
        "retrieved": [{"chunk_id": hit.chunk_id, "similarity": round(hit.similarity, 4)} for hit in answer.sources],
        "run": answer.run.model_dump(),
    }


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    settings = get_settings()
    entries = []
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        for expected, question in EXAMPLES:
            answer = answer_question(conn, settings, question, PARENT_ASIN)
            entry = run_entry(expected, question, PARENT_ASIN, answer)
            print(f"\n=== {question}\nexpected: {expected}, got: {entry['status']}\n{answer.answer}")
            entries.append(entry)

    RESULTS_DIR.mkdir(exist_ok=True)
    path = RESULTS_DIR / f"plain_rag_{settings.snapshot_id}.json"
    path.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"\nSaved {path}")


if __name__ == "__main__":
    main()