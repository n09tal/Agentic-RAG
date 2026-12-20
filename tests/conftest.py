import uuid

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pydantic import ValidationError

from backend.config import get_settings
from db.migrate import migrate
from ingest.db_writer import INSERT_ASPECT, MARK_LABELED, insert_chunks, insert_review, upsert_product

REVIEW_BODY = "They squeeze my head after an hour."
VECTOR = [1.0] + [0.0] * 1535


@pytest.fixture
def fresh_database_url():
    try:
        admin_url = get_settings().database_url
    except ValidationError:
        pytest.skip("DATABASE_URL is not configured")
    name = f"test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield make_conninfo(admin_url, dbname=name)
    finally:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def one_review_database_url(fresh_database_url):
    """One product (P1) with one labeled and embedded review, in snapshot demo-test."""
    migrate(fresh_database_url)
    with psycopg.connect(fresh_database_url, autocommit=True) as conn:
        upsert_product(conn, {"parent_asin": "P1", "title": "Sony WH-1000XM5", "brand": "Sony",
                              "model_number": "WH1000XM5/L", "category": None, "recorded_price": 398})
        insert_review(conn, {
            "review_id": "r_1", "parent_asin": "P1", "asin": "P1", "rating": 2, "title": "Tight",
            "body": REVIEW_BODY, "reviewed_at": "2023-01-01T00:00:00+00:00", "helpful_vote": 0,
            "verified_purchase": True, "review_language": "en", "language_approved": True,
            "snapshot_id": "demo-test", "source_file": "reviews.jsonl.gz", "source_line": 1,
        })
        insert_chunks(conn, "r_1", REVIEW_BODY, [[0, len(REVIEW_BODY)]])
        conn.execute("UPDATE review_chunks SET embedding = %s::vector, embedding_model = 'test-model'", (str(VECTOR),))
        label = {"review_id": "r_1", "label_version": "aspects-test", "aspect": "comfort", "sentiment": "negative",
                 "evidence_quote": REVIEW_BODY}
        conn.execute(INSERT_ASPECT, label)
        conn.execute(MARK_LABELED, label)
    return fresh_database_url
