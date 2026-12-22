import json

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from backend.config import Settings
from backend.tools.amazon.toolbox import TOOLS, ToolError, ToolUnavailableError, call_tool, run_tool
from tests.conftest import REVIEW_BODY, VECTOR

SETTINGS = Settings(_env_file=None, database_url="postgresql://unused", snapshot_id="demo-test",
                    label_version="aspects-test", embedding_model="test-model")


@pytest.fixture
def db(one_review_database_url, monkeypatch):
    """The question is embedded without calling Gemini."""
    monkeypatch.setattr("backend.tools.amazon.toolbox.embed_question", lambda settings, query: VECTOR)
    with psycopg.connect(one_review_database_url, autocommit=True) as conn:
        yield conn


def test_three_tools_answer_about_the_same_product(db):
    product = call_tool(db, SETTINGS, "find_products", {"query": "WH-1000XM5"})["products"][0]["parent_asin"]
    stats = call_tool(db, SETTINGS, "get_aspect_stats", {"parent_asin": product, "aspect": "comfort"})
    found = call_tool(db, SETTINGS, "search_reviews", {"parent_asin": product, "query": "too tight?"})

    assert (stats["negative"], stats["labeled_reviews"], stats["complaint_rate"]) == (1, 1, 1.0)
    assert [(hit["review_id"], hit["chunk_text"]) for hit in found["excerpts"]] == [("r_1", REVIEW_BODY)]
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


def test_a_failure_the_caller_cannot_fix_is_not_a_tool_error(fresh_database_url):
    no_database = make_conninfo(fresh_database_url, dbname="no_such_database")
    settings = SETTINGS.model_copy(update={"database_url": no_database})

    with pytest.raises(ToolUnavailableError) as raised:
        run_tool(settings, "find_products", {"query": "Sony"})

    assert str(raised.value) == "find_products could not run (OperationalError)."


def test_a_slow_query_is_reported_as_timed_out(one_review_database_url, monkeypatch):
    def slow_tool(conn, settings, name, arguments):
        conn.execute("SET statement_timeout = '50ms'")  # the read-only account stops after 5 s
        conn.execute("SELECT pg_sleep(1)")

    monkeypatch.setattr("backend.tools.amazon.toolbox.call_tool", slow_tool)
    settings = SETTINGS.model_copy(update={"readonly_database_url": one_review_database_url})

    with pytest.raises(ToolUnavailableError, match="the database query timed out"):
        run_tool(settings, "search_reviews", {"parent_asin": "P1", "query": "tight"})
