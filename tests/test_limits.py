"""Limits of the public page: questions per visitor, the shared daily model budget, and old rows."""

import hashlib

import psycopg
import pytest

from backend.agent.prompts import NOT_ENOUGH
from backend.api import limits
from backend.api.main import app
from backend.config import Settings, WebSettings, get_settings
from tests.test_chat import stream
from tests.conftest import asks_for, says
from tests.test_sessions import SONY_XM5, api, ask_ambiguous, choose, new_session  # noqa: F401 (api is a fixture)

VISITOR = "203.0.113.7"
TODAY = limits.TODAY


def settings_of(api, **changes) -> Settings:
    """Change the limits the API uses for the rest of the test."""
    settings = app.dependency_overrides[get_settings]().model_copy(update=changes)
    app.dependency_overrides[get_settings] = lambda: settings
    return settings


def asked(api, count=1, when="now()", model_calls=None, address="testclient"):
    """Rows of earlier questions. TestClient sends its requests from the address 'testclient'."""
    client = hashlib.sha256(address.encode()).hexdigest()
    with psycopg.connect(api.database_url, autocommit=True) as conn:
        for _ in range(count):
            conn.execute(f"INSERT INTO question_log (client_hash, asked_at, model_calls) VALUES (%s, {when}, %s)",
                         (client, model_calls))


def rows(api, query="SELECT count(*) FROM question_log"):
    with psycopg.connect(api.database_url, autocommit=True) as conn:
        return conn.execute(query).fetchall()


def admit(api, settings, address=VISITOR):
    with psycopg.connect(api.database_url, autocommit=True) as conn:
        return limits.admit(conn, settings, address)


def test_a_visitor_may_ask_three_questions_a_minute(api):
    settings = settings_of(api)
    for _ in range(3):
        admit(api, settings)

    with pytest.raises(limits.LimitError, match="wait a minute"):
        admit(api, settings)
    admit(api, settings, address="198.51.100.1")  # another visitor is not affected


def test_a_visitor_may_ask_ten_questions_a_day(api):
    settings = settings_of(api, questions_per_minute=100, model_calls_per_day=1000)
    for _ in range(10):
        admit(api, settings)

    with pytest.raises(limits.LimitError, match="today's question limit"):
        admit(api, settings)


def test_all_visitors_share_the_daily_model_budget(api):
    settings = settings_of(api, model_calls_per_day=18)
    asked(api, count=3, model_calls=4, address="198.51.100.1")
    asked(api, count=1, address="198.51.100.2")  # still running: counted as 4 model calls
    admit(api, settings)  # 16 model calls so far

    with pytest.raises(limits.LimitError, match="model budget"):
        admit(api, settings)  # the question admitted just now counts as 4 more


def test_the_budget_starts_again_at_midnight_pacific_time(api):
    settings = settings_of(api)
    asked(api, count=1, when=f"{TODAY} - interval '1 minute'", model_calls=100, address="198.51.100.1")

    admit(api, settings)


def test_rows_older_than_two_days_are_removed(api):
    asked(api, count=2, when="now() - interval '3 days'")

    admit(api, settings_of(api))

    assert rows(api) == [(1,)]


def test_only_a_hash_of_the_address_is_kept(api):
    admit(api, settings_of(api))

    assert rows(api, "SELECT client_hash FROM question_log") == [(hashlib.sha256(VISITOR.encode()).hexdigest(),)]


def test_a_question_over_the_limit_gets_429_and_does_not_run(api, gemini):
    asked(api, count=3)

    response = api.post("/chat", json={"question": "Is the WH-1000XM5 tight?"})

    assert (response.status_code, response.json()["detail"]) == (429, limits.TOO_FAST)
    assert gemini.requests == []


def test_a_finished_question_keeps_its_real_number_of_model_calls(api, gemini):
    api.tools.results["find_products"] = {"status": "matched", "products": [SONY_XM5]}
    gemini.script = [asks_for(("find_products", {"query": "WH-1000XM5"})), says(NOT_ENOUGH), says(NOT_ENOUGH)]

    result = stream(api, "/chat", {"question": "Is the WH-1000XM5 tight?"})[-1][1]

    assert rows(api, "SELECT model_calls FROM question_log") == [(result["model_calls"],)]


def test_a_question_of_an_ended_conversation_is_not_counted(api):
    response = api.post("/chat", json={"question": "Is it tight?", "session_token": "made-up"})

    assert response.status_code == 401
    assert rows(api) == [(0,)]


def test_a_refused_click_is_not_counted(api, gemini):
    token = new_session(api)
    request_id = ask_ambiguous(api, gemini, token)
    with psycopg.connect(api.database_url, autocommit=True) as conn:
        conn.execute("UPDATE pending_clarifications SET expires_at = now() - interval '1 second'")

    assert choose(api, token, request_id).status_code == 410
    assert rows(api) == [(1,)]  # only the question that listed the candidates


def test_a_click_over_the_limit_can_be_made_again_later(api, gemini):
    token = new_session(api)
    request_id = ask_ambiguous(api, gemini, token)
    asked(api, count=2)

    response = choose(api, token, request_id)

    assert (response.status_code, response.json()["detail"]) == (429, limits.TOO_FAST)
    assert rows(api, "SELECT consumed_at FROM pending_clarifications") == [(None,)]
    settings_of(api, questions_per_minute=100)
    gemini.script = [says(NOT_ENOUGH), says(NOT_ENOUGH)]
    assert stream(api, "/chat/choice", {"session_token": token, "request_id": request_id, "parent_asin": "P1"})


def test_plain_rag_questions_are_limited_too(api, monkeypatch):
    monkeypatch.setattr("backend.api.ask.answer_question", lambda *args: pytest.fail("the model was called"))
    asked(api, count=3)

    response = api.post("/ask", json={"question": "Is it tight?", "parent_asin": "P1"})

    assert (response.status_code, response.json()["detail"]) == (429, limits.TOO_FAST)


@pytest.mark.parametrize("field", ["session_token", "request_id", "parent_asin"])
def test_overlong_ids_are_rejected(api, field):
    body = {"session_token": "t", "request_id": "r", "parent_asin": "P1", field: "x" * 101}

    assert api.post("/chat/choice", json=body).status_code == 422


def test_conversations_are_kept_for_a_week(api):
    with psycopg.connect(api.database_url, autocommit=True) as conn:
        conn.execute("INSERT INTO chat_sessions (session_hash, created_at) VALUES "
                     "('old', now() - interval '8 days'), ('recent', now() - interval '6 days')")

    new_session(api)

    assert ("old",) not in rows(api, "SELECT session_hash FROM chat_sessions")
    assert ("recent",) in rows(api, "SELECT session_hash FROM chat_sessions")


def test_the_allowed_frontend_addresses_come_from_the_settings(monkeypatch):
    monkeypatch.setenv("FRONTEND_ORIGINS", '["https://demo.example.app"]')

    assert WebSettings(_env_file=None).frontend_origins == ["https://demo.example.app"]


def test_without_the_setting_only_the_local_page_is_allowed(monkeypatch):
    monkeypatch.delenv("FRONTEND_ORIGINS", raising=False)

    assert WebSettings(_env_file=None).frontend_origins == ["http://localhost:3000"]
