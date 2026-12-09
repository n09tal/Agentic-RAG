"""Find the review chunks of one product that are closest in meaning to a question."""

import psycopg
from psycopg.rows import class_row
from pydantic import BaseModel

from backend.config import Settings
from backend.llm import embed_texts, format_query

MAX_RESULTS = 20

# There is no vector index, so PostgreSQL compares the question with every chunk of the product (exact search).
SEARCH = """
SELECT c.chunk_id, c.review_id, r.parent_asin, r.rating, r.title,
       c.char_start, c.char_end, c.chunk_text,
       1 - (c.embedding <=> %(query)s::vector) AS similarity
FROM review_chunks c
JOIN reviews r USING (review_id)
WHERE r.parent_asin = %(parent_asin)s
  AND r.snapshot_id = %(snapshot_id)s
  AND c.embedding_model = %(model)s
ORDER BY c.embedding <=> %(query)s::vector, c.chunk_id
LIMIT %(limit)s
"""


class ReviewHit(BaseModel):
    chunk_id: str
    review_id: str
    parent_asin: str
    rating: int
    title: str
    char_start: int
    char_end: int
    chunk_text: str
    similarity: float


def embed_question(settings: Settings, question: str) -> list[float]:
    return embed_texts(settings, [format_query(question)])[0]


def search_reviews(conn: psycopg.Connection, settings: Settings, query_vector: list[float],
                   parent_asin: str, limit: int = 5) -> list[ReviewHit]:
    if not 1 <= limit <= MAX_RESULTS:
        raise ValueError(f"limit must be between 1 and {MAX_RESULTS}")
    params = {
        "query": str(query_vector),
        "parent_asin": parent_asin,
        "snapshot_id": settings.snapshot_id,
        "model": settings.embedding_model,
        "limit": limit,
    }
    with conn.cursor(row_factory=class_row(ReviewHit)) as cursor:
        return cursor.execute(SEARCH, params).fetchall()