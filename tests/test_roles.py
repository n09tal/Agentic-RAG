"""The backend's own database accounts can do their work and nothing else."""

from contextlib import contextmanager

import psycopg
import pytest
from psycopg import errors, sql

from backend.api import limits, sessions
from backend.config import Settings
from backend.mcp import server
from backend.mcp.client import server_process
from backend.tools.amazon.toolbox import call_tool
from db.roles import RoleError, enable_logins, password_for
from tests.conftest import VECTOR
from tests.test_toolbox import SETTINGS


@pytest.fixture
def conn(one_review_database_url, monkeypatch):
    monkeypatch.setattr("backend.tools.amazon.toolbox.embed_question", lambda settings, query: VECTOR)
    with psycopg.connect(one_review_database_url, autocommit=True) as conn:
        yield conn


@contextmanager
def acting_as(conn, role):
    """Run the next statements with the rights of `role`, as if the backend had logged in with it."""
    conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
    try:
        yield conn
    finally:
        conn.execute("RESET ROLE")


def test_the_read_only_account_runs_the_three_tools(conn):
    with acting_as(conn, "rag_readonly"):
        product = call_tool(conn, SETTINGS, "find_products", {"query": "WH-1000XM5"})["products"][0]["parent_asin"]
        stats = call_tool(conn, SETTINGS, "get_aspect_stats", {"parent_asin": product, "aspect": "comfort"})
        found = call_tool(conn, SETTINGS, "search_reviews", {"parent_asin": product, "query": "too tight?"})
        review = conn.execute("SELECT title FROM reviews WHERE review_id = 'r_1'").fetchone()

    assert (stats["negative"], stats["labeled_reviews"]) == (1, 1)
    assert [hit["review_id"] for hit in found["excerpts"]] == ["r_1"]
    assert review == ("Tight",)


@pytest.mark.parametrize("statement", [
    "UPDATE products SET title = 'changed'",
    "DELETE FROM reviews",
    "INSERT INTO review_aspects SELECT * FROM review_aspects",
    "SELECT * FROM chat_sessions",
    "SELECT * FROM schema_migrations",
    "CREATE TABLE notes (text TEXT)",
])
def test_the_read_only_account_cannot_change_or_see_anything_else(conn, statement):
    with acting_as(conn, "rag_readonly"), pytest.raises(errors.InsufficientPrivilege):
        conn.execute(statement)


def test_the_session_account_keeps_conversations_and_choices(conn):
    with acting_as(conn, "rag_session"):
        token = sessions.create_session(conn)
        session_hash = sessions.hash_token(token)
        sessions.remember(conn, session_hash, "Is the Sony WH-1000XM5 comfortable?", {"P1": "Sony WH-1000XM5"})
        sessions.save_choice(conn, "req_1", session_hash, "Is the Sony XM tight?", ["P1"])
        claimed = sessions.claim_choice(conn, session_hash, "req_1", "P1")
        sessions.drop_open_choices(conn, session_hash)
        conversation = sessions.find_conversation(conn, token)
        sessions.create_session(conn, previous_token=token)
        question_id = limits.admit(conn, SETTINGS, "203.0.113.7")
        conn.execute("UPDATE question_log SET model_calls = 3 WHERE id = %s", (question_id,))

    assert claimed == ("Is the Sony XM tight?", {"P1": "Sony WH-1000XM5"})
    assert conversation.products == {"P1": "Sony WH-1000XM5"}


@pytest.mark.parametrize("statement", [
    "SELECT body FROM reviews",
    "SELECT brand FROM products",
    "UPDATE products SET title = 'changed'",
    "DELETE FROM products",
    "SELECT * FROM schema_migrations",
])
def test_the_session_account_cannot_change_or_read_the_reviews(conn, statement):
    with acting_as(conn, "rag_session"), pytest.raises(errors.InsufficientPrivilege):
        conn.execute(statement)


def test_every_statement_of_the_two_accounts_stops_after_5_seconds(conn):
    rows = dict(conn.execute(
        "SELECT rolname, rolconfig FROM pg_roles WHERE rolname IN ('rag_readonly', 'rag_session')"
    ).fetchall())

    assert set(rows["rag_readonly"]) == {"statement_timeout=5s", "default_transaction_read_only=on"}
    assert rows["rag_session"] == ["statement_timeout=5s"]


def test_without_their_own_urls_the_accounts_fall_back_to_database_url():
    owner = Settings(_env_file=None, database_url="postgresql://owner")
    split = Settings(_env_file=None, database_url="postgresql://owner",
                     readonly_database_url="postgresql://reader", session_database_url="postgresql://session")

    assert (owner.reader_url, owner.session_url) == ("postgresql://owner", "postgresql://owner")
    assert (split.reader_url, split.session_url) == ("postgresql://reader", "postgresql://session")


def test_the_tool_server_gets_only_the_read_only_account():
    settings = Settings(_env_file=None, database_url="postgresql://rag:owner@db/rag",
                        readonly_database_url="postgresql://rag_readonly:reader@db/rag",
                        session_database_url="postgresql://rag_session:session@db/rag")

    env = server_process(settings).env

    assert env["DATABASE_URL"] == "postgresql://rag_readonly:reader@db/rag"
    assert "READONLY_DATABASE_URL" not in env and "SESSION_DATABASE_URL" not in env
    assert not any("owner" in value or "session@" in value for value in env.values())


def test_the_tool_server_does_not_read_env_file(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("SESSION_DATABASE_URL=postgresql://rag_session:session@db/rag\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://rag_readonly:reader@db/rag")
    started = []

    async def fake_serve(settings):
        started.append(settings)

    monkeypatch.setattr("backend.mcp.server.serve", fake_serve)
    server.main()

    assert started[0].database_url == "postgresql://rag_readonly:reader@db/rag"
    assert started[0].session_database_url is None


def test_a_password_is_taken_only_from_the_url_of_its_own_account():
    assert password_for("rag_readonly", "postgresql://rag_readonly:secret@127.0.0.1:5433/rag") == "secret"
    with pytest.raises(RoleError, match="not as rag_readonly"):
        password_for("rag_readonly", "postgresql://rag:secret@127.0.0.1:5433/rag")
    with pytest.raises(RoleError, match="no password"):
        password_for("rag_session", "postgresql://rag_session@127.0.0.1:5433/rag")


def test_no_password_changes_when_one_url_is_wrong():
    urls = {"rag_readonly": "postgresql://rag_readonly:secret@db/rag", "rag_session": "postgresql://rag@db/rag"}

    with pytest.raises(RoleError):
        enable_logins("postgresql://unreachable", urls)  # fails before connecting
