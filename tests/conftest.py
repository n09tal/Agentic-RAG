import asyncio
import uuid
from types import SimpleNamespace

import psycopg
import pytest
from google.genai import types
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pydantic import ValidationError

from backend.config import get_settings
from backend.tools.amazon.toolbox import list_tools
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


def asks_for(*calls):
    """A Gemini message that asks for tools: (name, arguments) pairs."""
    return types.Content(role="model", parts=[
        types.Part(function_call=types.FunctionCall(id=f"call_{number}", name=name, args=arguments))
        for number, (name, arguments) in enumerate(calls)
    ])


def says(text):
    """A Gemini message with a final answer, after a thought that must not be shown."""
    return types.Content(role="model", parts=[types.Part(text="Let me think.", thought=True), types.Part(text=text)])


class FakeTools:
    """Returns the prepared result of each tool and remembers the calls."""

    def __init__(self, **results):
        self.results = results
        self.calls = []

    async def list_tools(self):
        return list_tools()

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        result = self.results.get(name, {"ok": True})
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def gemini(monkeypatch):
    """Put the model's messages into `script`; `requests` keeps what the agent sent each time."""
    gemini = SimpleNamespace(script=[], requests=[])

    async def fake_generate(settings, system, messages, tools, may_call_tools):
        gemini.requests.append({"messages": list(messages), "tools": tools, "may_call_tools": may_call_tools})
        step = gemini.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return await step if asyncio.iscoroutine(step) else step

    monkeypatch.setattr("backend.agent.nodes.generate_with_tools", fake_generate)
    return gemini
