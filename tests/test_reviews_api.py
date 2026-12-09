import psycopg
import pytest
from fastapi.testclient import TestClient

from backend.api.main import app
from backend.config import Settings, get_settings
from db.migrate import migrate
from ingest.db_writer import insert_review, upsert_product

client = TestClient(app)


def add_review(conn, review_id, line, parent_asin="P1", snapshot_id="demo-test"):
    insert_review(conn, {
        "review_id": review_id, "parent_asin": parent_asin, "asin": parent_asin, "rating": 2,
        "title": "Too tight", "body": "Line one.<br />Line two.", "reviewed_at": "2023-01-01T00:00:00+00:00",
        "helpful_vote": 3, "verified_purchase": True, "review_language": "en", "language_approved": True,
        "snapshot_id": snapshot_id, "source_file": "reviews.jsonl.gz", "source_line": line,
    })


@pytest.fixture
def db(fresh_database_url):
    migrate(fresh_database_url)
    with psycopg.connect(fresh_database_url, autocommit=True) as conn:
        for asin, title in [("P1", "Beta Headphones"), ("P2", "Alpha Headphones"), ("P3", "Unused")]:
            upsert_product(conn, {"parent_asin": asin, "title": title, "brand": None, "model_number": None,
                                  "category": None, "recorded_price": None})
        add_review(conn, "r_1", 1)
        add_review(conn, "r_2", 2)
        add_review(conn, "r_3", 3, parent_asin="P2")
        add_review(conn, "r_hidden", 4, parent_asin="P3", snapshot_id="speed-test")
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, database_url=fresh_database_url, snapshot_id="demo-test"
    )
    yield
    app.dependency_overrides.clear()


def test_products_of_the_snapshot_are_listed_with_review_counts(db):
    response = client.get("/products")

    assert response.status_code == 200
    assert response.json() == [
        {"parent_asin": "P2", "title": "Alpha Headphones", "review_count": 1},
        {"parent_asin": "P1", "title": "Beta Headphones", "review_count": 2},
    ]


def test_original_review_is_returned_verbatim(db):
    response = client.get("/reviews/r_1")

    assert response.status_code == 200
    review = response.json()
    assert review["body"] == "Line one.<br />Line two."
    assert review["rating"] == 2
    assert review["parent_asin"] == "P1"


@pytest.mark.parametrize("review_id", ["r_missing", "r_hidden"])
def test_unknown_or_unpublished_review_is_not_found(db, review_id):
    response = client.get(f"/reviews/{review_id}")

    assert response.status_code == 404