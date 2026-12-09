import psycopg
import pytest

from backend.config import Settings
from backend.tools.amazon.search_reviews import search_reviews
from db.migrate import migrate
from evals.exact_search import result_entry
from ingest.db_writer import insert_chunks, insert_review, upsert_product

SETTINGS = Settings(_env_file=None, database_url="postgresql://unused", snapshot_id="demo-test",
                    embedding_model="test-model")


def vector(x: float, y: float) -> list[float]:
    return [x, y] + [0.0] * 1534


QUESTION = vector(1, 0)


def add_review(conn, review_id, line, embedding, parent_asin="P1", snapshot_id="demo-test", model="test-model"):
    body = f"Text of {review_id}."
    insert_review(conn, {
        "review_id": review_id, "parent_asin": parent_asin, "asin": parent_asin, "rating": 4,
        "title": "Title", "body": body, "reviewed_at": "2023-01-01T00:00:00+00:00", "helpful_vote": 0,
        "verified_purchase": True, "review_language": "en", "language_approved": True,
        "snapshot_id": snapshot_id, "source_file": "reviews.jsonl.gz", "source_line": line,
    })
    insert_chunks(conn, review_id, body, [[0, len(body)]])
    if embedding:
        conn.execute("UPDATE review_chunks SET embedding = %s::vector, embedding_model = %s WHERE review_id = %s",
                     (str(embedding), model, review_id))


@pytest.fixture
def db(fresh_database_url):
    migrate(fresh_database_url)
    with psycopg.connect(fresh_database_url, autocommit=True) as conn:
        for asin in ("P1", "P2"):
            upsert_product(conn, {"parent_asin": asin, "title": asin, "brand": None, "model_number": None,
                                  "category": None, "recorded_price": None})
        add_review(conn, "r_far", 1, vector(0, 1))
        add_review(conn, "r_near", 2, vector(1, 0.1))
        add_review(conn, "r_middle", 3, vector(1, 1))
        yield conn


def found(conn, **kwargs):
    return [hit.review_id for hit in search_reviews(conn, SETTINGS, QUESTION, "P1", **kwargs)]


def test_closest_reviews_come_first(db):
    assert found(db) == ["r_near", "r_middle", "r_far"]
    assert found(db, limit=1) == ["r_near"]


def test_a_hit_points_back_to_the_original_review(db):
    hit = search_reviews(db, SETTINGS, QUESTION, "P1")[0]

    body = db.execute("SELECT body FROM reviews WHERE review_id = %s", (hit.review_id,)).fetchone()[0]
    assert body[hit.char_start:hit.char_end] == hit.chunk_text
    assert hit.similarity == pytest.approx(0.995, abs=0.001)


def test_other_products_snapshots_models_and_unembedded_chunks_are_never_returned(db):
    add_review(db, "r_other_product", 10, QUESTION, parent_asin="P2")
    add_review(db, "r_other_snapshot", 11, QUESTION, snapshot_id="speed-test")
    add_review(db, "r_other_model", 12, QUESTION, model="another-model")
    add_review(db, "r_not_embedded", 13, None)

    assert found(db) == ["r_near", "r_middle", "r_far"]


def test_unknown_product_finds_nothing(db):
    assert search_reviews(db, SETTINGS, QUESTION, "P404") == []


@pytest.mark.parametrize("limit", [0, 21])
def test_limit_is_bounded(db, limit):
    with pytest.raises(ValueError, match="between 1 and 20"):
        found(db, limit=limit)


def test_saved_results_contain_no_review_text(db):
    entry = result_entry("Q?", "P1", search_reviews(db, SETTINGS, QUESTION, "P1", limit=1))

    assert entry["hits"] == [{"chunk_id": "r_near:1", "similarity": 0.995}]