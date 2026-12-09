"""Embed the chunks of a snapshot that do not have an embedding yet.

Every batch is saved as soon as it arrives, so an interrupted run can simply be started again:
chunks that already have an embedding are never sent to the API twice.

Usage:
    uv run python -m ingest.embed_chunks --snapshot-id demo-v1 --limit 20
    uv run python -m ingest.embed_chunks --snapshot-id demo-v1
"""

import argparse
import html
import sys
import time
from collections.abc import Callable
from itertools import batched

import psycopg
from google.genai import errors

from backend.config import get_settings
from backend.llm import embed_texts, format_document
from ingest.chunk_reviews import PARAGRAPH_BREAK

BATCH_SIZE = 20
TEXTS_PER_MINUTE = 80
RETRY_CODES = {429, 500, 503, 504}
RETRY_WAITS = (30, 60)

PENDING_CHUNKS = """
SELECT c.chunk_id, r.title, c.chunk_text
FROM review_chunks c
JOIN reviews r USING (review_id)
WHERE r.snapshot_id = %s AND c.embedding IS NULL
ORDER BY c.chunk_id
LIMIT %s
"""
OTHER_MODELS = """
SELECT DISTINCT embedding_model FROM review_chunks
WHERE embedding_model IS NOT NULL AND embedding_model <> %s
"""
SAVE_EMBEDDING = """
UPDATE review_chunks SET embedding = %s::vector, embedding_model = %s
WHERE chunk_id = %s
"""
PROGRESS = """
SELECT count(c.embedding), count(*)
FROM review_chunks c
JOIN reviews r USING (review_id)
WHERE r.snapshot_id = %s
"""

Embed = Callable[[list[str]], list[list[float]]]


class EmbeddingError(RuntimeError):
    pass


def embedding_input(title: str, chunk_text: str) -> str:
    return format_document(html.unescape(PARAGRAPH_BREAK.sub("\n", chunk_text)), html.unescape(title))


def embed_with_retry(embed: Embed, texts: list[str], sleep: Callable[[float], None]) -> list[list[float]]:
    for wait in (*RETRY_WAITS, None):
        try:
            return embed(texts)
        except errors.APIError as error:
            daily_quota_used_up = "PerDay" in str(error)
            if wait is None or error.code not in RETRY_CODES or daily_quota_used_up:
                raise
            print(f"  Gemini returned {error.code}; retrying in {wait} s")
            sleep(wait)


def progress(conn: psycopg.Connection, snapshot_id: str) -> tuple[int, int]:
    return conn.execute(PROGRESS, (snapshot_id,)).fetchone()


def embed_snapshot(conn: psycopg.Connection, snapshot_id: str, embed: Embed, model: str,
                   limit: int | None = None, sleep: Callable[[float], None] = time.sleep) -> int:
    others = [row[0] for row in conn.execute(OTHER_MODELS, (model,))]
    if others:
        raise EmbeddingError(f"Stored embeddings use {others}, not {model}. Vectors of different models cannot be mixed.")
    if progress(conn, snapshot_id)[1] == 0:
        raise EmbeddingError(f"No chunks for snapshot {snapshot_id}. Run ingest.chunk_reviews first.")

    pending = conn.execute(PENDING_CHUNKS, (snapshot_id, limit)).fetchall()
    saved = 0
    for batch in batched(pending, BATCH_SIZE):
        if saved:
            sleep(60 * BATCH_SIZE / TEXTS_PER_MINUTE)
        vectors = embed_with_retry(embed, [embedding_input(title, text) for _, title, text in batch], sleep)
        if len(vectors) != len(batch):
            raise EmbeddingError(f"Sent {len(batch)} texts but received {len(vectors)} embeddings.")
        with conn.transaction():
            for (chunk_id, _, _), vector in zip(batch, vectors):
                conn.execute(SAVE_EMBEDDING, (str(vector), model, chunk_id))
        saved += len(batch)
        print(f"  {saved}/{len(pending)} saved")
    return saved


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot-id", required=True)
    parser.add_argument("--limit", type=int, help="embed at most this many chunks in this run")
    args = parser.parse_args()

    settings = get_settings()
    stopped = None
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        try:
            embed_snapshot(conn, args.snapshot_id, lambda texts: embed_texts(settings, texts),
                           settings.embedding_model, args.limit)
        except errors.APIError as error:
            stopped = error
        done, total = progress(conn, args.snapshot_id)

    print(f"Snapshot {args.snapshot_id}: {done}/{total} chunks embedded with {settings.embedding_model}")
    if stopped:
        sys.exit(f"Stopped by Gemini ({stopped.code}): {stopped.message}\nSaved work is kept; run the command again later.")


if __name__ == "__main__":
    main()