"""Run fixed questions through exact vector search: the baseline for later experiments.

Usage:
    uv run python -m evals.exact_search          # print the results
    uv run python -m evals.exact_search --save   # also save them (every chunk must be embedded)
"""

import argparse
import json
import sys
from pathlib import Path

import psycopg

from backend.config import get_settings
from backend.tools.amazon.search_reviews import ReviewHit, embed_question, search_reviews
from ingest.demo_products import DEMO_PRODUCTS
from ingest.embed_chunks import progress

RESULTS_DIR = Path(__file__).parent / "results"
TOP_K = 5
QUESTIONS = [
    "Do these headphones feel too tight after a while?",
    "How long does the battery last?",
    "How well does the noise cancellation work?",
]


def result_entry(question: str, parent_asin: str, hits: list[ReviewHit]) -> dict:
    """Keep ids and scores only: review text must not be committed."""
    return {
        "question": question,
        "parent_asin": parent_asin,
        "hits": [{"chunk_id": hit.chunk_id, "similarity": round(hit.similarity, 4)} for hit in hits],
    }


def print_hits(question: str, product: str, hits: list[ReviewHit]) -> None:
    print(f"\n=== {question} [{product}]")
    for hit in hits:
        print(f"  {hit.similarity:.3f}  {hit.review_id}  {hit.rating} stars  {hit.chunk_text[:150]!r}")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()

    settings = get_settings()
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        done, total = progress(conn, settings.snapshot_id)
        print(f"Snapshot {settings.snapshot_id}: {done}/{total} chunks are searchable")
        if args.save and done < total:
            sys.exit("Not saving a baseline from incomplete data. Run ingest.embed_chunks first.")

        results = []
        for question in QUESTIONS:
            vector = embed_question(settings, question)
            for parent_asin, product in DEMO_PRODUCTS.items():
                hits = search_reviews(conn, settings, vector, parent_asin, TOP_K)
                print_hits(question, product, hits)
                results.append(result_entry(question, parent_asin, hits))

    if args.save:
        RESULTS_DIR.mkdir(exist_ok=True)
        path = RESULTS_DIR / f"exact_search_{settings.snapshot_id}.json"
        report = {"snapshot_id": settings.snapshot_id, "embedding_model": settings.embedding_model,
                  "method": "exact cosine", "top_k": TOP_K, "chunks": total, "results": results}
        path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"\nSaved {path}")


if __name__ == "__main__":
    main()