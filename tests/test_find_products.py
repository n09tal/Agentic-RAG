import psycopg
import pytest

from backend.config import Settings
from backend.tools.amazon.find_products import find_products
from db.migrate import migrate
from ingest.db_writer import insert_review, upsert_product

SETTINGS = Settings(_env_file=None, database_url="postgresql://unused", snapshot_id="demo-test")
SONY, SENNHEISER = "B_SONY", "B_SENN"
PRODUCTS = [
    (SONY, "Sony WH-1000XM5 Wireless Industry Leading Headphones, Midnight Blue", "Sony", "WH1000XM5/L", 398),
    (SENNHEISER, "Sennheiser Momentum 4 Wireless Headphones - 60h Battery Life", "Sennheiser", "509267", None),
]


def add_product(conn, parent_asin, title, brand, model_number, price):
    upsert_product(conn, {"parent_asin": parent_asin, "title": title, "brand": brand, "model_number": model_number,
                          "category": None, "recorded_price": price})


@pytest.fixture
def db(fresh_database_url):
    migrate(fresh_database_url)
    with psycopg.connect(fresh_database_url, autocommit=True) as conn:
        for product in PRODUCTS:
            add_product(conn, *product)
        for line, snapshot_id in enumerate(["demo-test", "speed-test"], start=1):
            insert_review(conn, {
                "review_id": f"r_{line}", "parent_asin": SONY, "asin": SONY, "rating": 4, "title": "Ok",
                "body": "Text.", "reviewed_at": "2023-01-01T00:00:00+00:00", "helpful_vote": 0,
                "verified_purchase": True, "review_language": "en", "language_approved": True,
                "snapshot_id": snapshot_id, "source_file": "reviews.jsonl.gz", "source_line": line,
            })
        yield conn


def found(conn, query):
    result = find_products(conn, SETTINGS, query)
    return result.status, [product.parent_asin for product in result.products]


@pytest.mark.parametrize("query", [
    "WH-1000XM5", "WH1000XM5", "wh 1000 xm5", "Sony WH-1000XM5 headphones", "索尼 WH-1000XM5", "索尼WH1000XM5耳机",
])
def test_full_model_number_always_finds_the_same_product(db, query):
    assert found(db, query) == ("matched", [SONY])


def test_product_name_with_its_number_is_a_match(db):
    assert found(db, "Sennheiser Momentum 4") == ("matched", [SENNHEISER])
    assert found(db, "momentum 4 headphones") == ("matched", [SENNHEISER])


@pytest.mark.parametrize("query, candidate", [
    ("Sony XM5", SONY), ("WH-1000XM", SONY), ("Sony", SONY), ("Senheiser momentum", SENNHEISER),
])
def test_short_or_misspelled_names_need_a_choice(db, query, candidate):
    assert found(db, query) == ("needs_choice", [candidate])


@pytest.mark.parametrize("query", ["Sony WH-1000XM4", "WH-1000XM50", "Momentum 3"])
def test_another_model_is_never_reported_as_a_match(db, query):
    assert found(db, query)[0] == "needs_choice"


def test_two_products_with_the_same_model_number_need_a_choice(db):
    add_product(db, "B_SONY_2", "Sony WH-1000XM5 Headphones, Silver", "Sony", "WH-1000XM5/S", 350)

    status, products = found(db, "WH-1000XM5")

    assert status == "needs_choice"
    assert set(products) == {SONY, "B_SONY_2"}


@pytest.mark.parametrize("query", ["Bose QuietComfort 45", "kitchen blender", "索尼头戴耳机", "?"])
def test_products_outside_the_dataset_are_not_found(db, query):
    assert found(db, query) == ("not_found", [])


def test_missing_price_and_zero_reviews_are_reported_as_they_are(db):
    sony = find_products(db, SETTINGS, "WH-1000XM5").products[0]
    sennheiser = find_products(db, SETTINGS, "Momentum 4").products[0]

    assert (sony.recorded_price, sony.review_count) == (398.0, 1)
    assert (sennheiser.recorded_price, sennheiser.review_count) == (None, 0)
