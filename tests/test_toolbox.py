import json

import psycopg
import pytest

from backend.config import Settings
from backend.tools.amazon.toolbox import TOOLS, ToolError, call_tool
from db.migrate import migrate
from ingest.db_writer import INSERT_ASPECT, MARK_LABELED, insert_chunks, insert_review, upsert_product

SETTINGS = Settings(_env_file=None, database_url="postgresql://unused", snapshot_id="demo-test",
                    label_version="aspects-test", embedding_model="test-model")
BODY = "They squeeze my head after an hour."
VECTOR = [1.0] + [0.0] * 1535


@pytest.fixture
def db(fresh_database_url, monkeypatch):
    """One product with one labeled and embedded review; the question is embedded without calling Gemini."""
    monkeypatch.setattr("backend.tools.amazon.toolbox.embed_question", lambda settings, query: VECTOR)
    migrate(fresh_database_url)
    with psycopg.connect(fresh_database_url, autocommit=True) as conn:
        upsert_product(conn, {"parent_asin": "P1", "title": "Sony WH-1000XM5", "brand": "Sony",
                              "model_number": "WH1000XM5/L", "category": None, "recorded_price": 398})
        insert_review(conn, {
            "review_id": "r_1", "parent_asin": "P1", "asin": "P1", "rating": 2, "title": "Tight", "body": BODY,
            "reviewed_at": "2023-01-01T00:00:00+00:00", "helpful_vote": 0, "verified_purchase": True,
            "review_language": "en", "language_approved": True, "snapshot_id": "demo-test",
            "source_file": "reviews.jsonl.gz", "source_line": 1,
        })
        insert_chunks(conn, "r_1", BODY, [[0, len(BODY)]])
        conn.execute("UPDATE review_chunks SET embedding = %s::vector, embedding_model = 'test-model'", (str(VECTOR),))
        label = {"review_id": "r_1", "label_version": "aspects-test", "aspect": "comfort", "sentiment": "negative",
                 "evidence_quote": BODY}
        conn.execute(INSERT_ASPECT, label)
        conn.execute(MARK_LABELED, label)
        yield conn


def test_three_tools_answer_about_the_same_product(db):
    product = call_tool(db, SETTINGS, "find_products", {"query": "WH-1000XM5"})["products"][0]["parent_asin"]
    stats = call_tool(db, SETTINGS, "get_aspect_stats", {"parent_asin": product, "aspect": "comfort"})
    found = call_tool(db, SETTINGS, "search_reviews", {"parent_asin": product, "query": "too tight?"})

    assert (stats["negative"], stats["labeled_reviews"], stats["complaint_rate"]) == (1, 1, 1.0)
    assert [(hit["review_id"], hit["chunk_text"]) for hit in found["excerpts"]] == [("r_1", BODY)]
    assert product == stats["parent_asin"] == found["parent_asin"] == "P1"
    assert stats["snapshot_id"] == found["snapshot_id"] == "demo-test"
    json.dumps([stats, found])


@pytest.mark.parametrize("name, arguments, message", [
    ("drop_tables", {}, "Unknown tool"),
    ("find_products", {"query": "  "}, "query"),
    ("find_products", {"query": "Sony", "table": "reviews"}, "table"),
    ("get_aspect_stats", {"parent_asin": "P1", "aspect": "price"}, "aspect"),
    ("get_aspect_stats", {"aspect": "comfort"}, "parent_asin"),
    ("search_reviews", {"parent_asin": "P1", "query": "tight", "limit": 500}, "limit"),
])
def test_bad_calls_are_rejected_with_a_readable_reason(db, name, arguments, message):
    with pytest.raises(ToolError, match=message):
        call_tool(db, SETTINGS, name, arguments)


@pytest.mark.parametrize("name, arguments", [
    ("get_aspect_stats", {"aspect": "comfort"}), ("search_reviews", {"query": "too tight?"}),
])
def test_an_invented_product_id_is_rejected(db, name, arguments):
    with pytest.raises(ToolError, match="Call find_products first"):
        call_tool(db, SETTINGS, name, {"parent_asin": "B000000000", **arguments})


def test_every_tool_describes_itself_and_its_arguments():
    assert list(TOOLS) == ["find_products", "get_aspect_stats", "search_reviews"]
    for tool in TOOLS.values():
        schema = tool.args.model_json_schema()
        assert tool.description
        assert schema["additionalProperties"] is False
        assert schema["required"]
