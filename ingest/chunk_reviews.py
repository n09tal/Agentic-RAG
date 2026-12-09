"""Split approved reviews into searchable chunks and store them in review_chunks.

Rules (frozen per snapshot; changing them means rebuilding chunks and embeddings):
- A review of at most MAX_CHARS characters stays whole.
- A longer review is split at paragraph breaks (<br /> runs); a paragraph longer than
  MAX_CHARS is packed sentence by sentence; a sentence longer than MAX_CHARS is cut at a space.
- A piece shorter than MIN_CHARS is merged with its neighbour when the result still fits.
- Every chunk is a verbatim slice: chunk_text == body[char_start:char_end].

Usage:
    uv run python -m ingest.chunk_reviews --snapshot-id demo-v1
"""

import argparse
import re

import psycopg

from backend.config import get_settings
from ingest.db_writer import insert_chunks

MAX_CHARS = 800
MIN_CHARS = 200
PARAGRAPH_BREAK = re.compile(r"(?:\s*<br\s*/?>\s*)+", re.IGNORECASE)
SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+")

Span = tuple[int, int]

SNAPSHOT_REVIEWS = """
SELECT review_id, body FROM reviews WHERE snapshot_id = %s ORDER BY review_id
"""
STORED_CHUNKS = """
SELECT c.review_id, c.chunk_no, c.char_start, c.char_end
FROM review_chunks c
JOIN reviews r USING (review_id)
WHERE r.snapshot_id = %s
ORDER BY c.review_id, c.chunk_no
"""


class ChunkingError(RuntimeError):
    pass


def strip_span(body: str, start: int, end: int) -> Span | None:
    while start < end and body[start].isspace():
        start += 1
    while end > start and body[end - 1].isspace():
        end -= 1
    return (start, end) if start < end else None


def split_span(body: str, span: Span, pattern: re.Pattern) -> list[Span]:
    start, end = span
    pieces, cursor = [], start
    for match in pattern.finditer(body, start, end):
        pieces.append((cursor, match.start()))
        cursor = match.end()
    pieces.append((cursor, end))
    return [piece for piece in (strip_span(body, a, b) for a, b in pieces) if piece]


def hard_split(body: str, span: Span) -> list[Span]:
    start, end = span
    pieces = []
    while end - start > MAX_CHARS:
        cut = body.rfind(" ", start + 1, start + MAX_CHARS + 1)
        if cut <= start:
            cut = start + MAX_CHARS
        pieces.append(strip_span(body, start, cut))
        start = strip_span(body, cut, end)[0]
    pieces.append((start, end))
    return pieces


def merge(spans: list[Span], min_chars: int) -> list[Span]:
    merged: list[Span] = []
    for start, end in spans:
        if merged:
            prev_start, prev_end = merged[-1]
            small = prev_end - prev_start < min_chars or end - start < min_chars
            if small and end - prev_start <= MAX_CHARS:
                merged[-1] = (prev_start, end)
                continue
        merged.append((start, end))
    return merged


def chunk_ranges(body: str) -> list[Span]:
    whole = strip_span(body, 0, len(body))
    if whole is None:
        return []
    if whole[1] - whole[0] <= MAX_CHARS:
        return [whole]

    pieces: list[Span] = []
    for paragraph in split_span(body, whole, PARAGRAPH_BREAK):
        if paragraph[1] - paragraph[0] <= MAX_CHARS:
            pieces.append(paragraph)
            continue
        sentences = [
            piece
            for sentence in split_span(body, paragraph, SENTENCE_BREAK)
            for piece in hard_split(body, sentence)
        ]
        # min_chars=MAX_CHARS makes every sentence "small": plain greedy packing.
        pieces.extend(merge(sentences, min_chars=MAX_CHARS))
    return merge(pieces, min_chars=MIN_CHARS)


def chunk_snapshot(conn: psycopg.Connection, snapshot_id: str) -> dict:
    reviews = conn.execute(SNAPSHOT_REVIEWS, (snapshot_id,)).fetchall()
    if not reviews:
        raise ChunkingError(f"No reviews for snapshot {snapshot_id}. Run ingest.import_snapshot first.")
    planned = {review_id: chunk_ranges(body) for review_id, body in reviews}
    empty = [review_id for review_id, ranges in planned.items() if not ranges]
    if empty:
        raise ChunkingError(f"{len(empty)} review(s) have an empty body, e.g. {empty[0]}.")

    with conn.transaction():
        inserted = sum(insert_chunks(conn, review_id, body, planned[review_id]) for review_id, body in reviews)

        stored: dict[str, list[tuple]] = {}
        for review_id, chunk_no, start, end in conn.execute(STORED_CHUNKS, (snapshot_id,)):
            stored.setdefault(review_id, []).append((chunk_no, start, end))
        conflicts = [
            review_id for review_id, ranges in planned.items()
            if stored.get(review_id) != [(no, start, end) for no, (start, end) in enumerate(ranges, start=1)]
        ]
        if conflicts:
            raise ChunkingError(
                f"{len(conflicts)} review(s) already have different chunks, e.g. {conflicts[0]}. "
                "Nothing was written."
            )

    total = sum(len(ranges) for ranges in planned.values())
    return {"reviews": len(reviews), "chunks": total, "inserted": inserted, "skipped": total - inserted,
            "multi_chunk_reviews": sum(len(ranges) > 1 for ranges in planned.values())}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot-id", required=True)
    args = parser.parse_args()

    with psycopg.connect(get_settings().database_url, autocommit=True) as conn:
        result = chunk_snapshot(conn, args.snapshot_id)

    print(f"Snapshot {args.snapshot_id}: {result['reviews']} reviews -> {result['chunks']} chunks "
          f"({result['multi_chunk_reviews']} reviews split); "
          f"{result['inserted']} inserted, {result['skipped']} already present")


if __name__ == "__main__":
    main()