"""Conversations and product choices kept in the database: follow-ups, one click per choice, expiry."""

import threading
from contextlib import asynccontextmanager

import psycopg
import pytest
from fastapi.testclient import TestClient

from backend.agent.prompts import NOT_ENOUGH
from backend.api import sessions
from backend.api.chat import SERVICE_UNAVAILABLE, SESSION_EXPIRED
from backend.api.main import app
from backend.config import Settings, get_settings
from ingest.db_writer import upsert_product
from tests.conftest import FakeTools, asks_for, says
from tests.test_chat import stream

SONY_XM5 = {"parent_asin": "P1", "title": "Sony WH-1000XM5"}
SONY_XM4 = {"parent_asin": "P2", "title": "Sony WH-1000XM4"}
AMBIGUOUS = "Is the Sony XM tight?"


@pytest.fixture
def api(one_review_database_url, monkeypatch):
    """The API on a test database with products P1 and P2, and fake tools in `api.tools`."""
    with psycopg.connect(one_review_database_url, autocommit=True) as conn:
        upsert_product(conn, {"parent_asin": "P2", "title": "Sony WH-1000XM4", "brand": "Sony",
                              "model_number": "WH1000XM4/B", "category": None, "recorded_price": 348})
    tools = FakeTools(find_products={"status": "needs_choice", "products": [SONY_XM5, SONY_XM4]})

    @asynccontextmanager
    async def fake_executor(settings):
        yield tools

    monkeypatch.setattr("backend.api.chat.open_executor", fake_executor)
    settings = Settings(_env_file=None, database_url=one_review_database_url)
    app.dependency_overrides[get_settings] = lambda: settings
    client = TestClient(app)
    client.tools = tools
    client.database_url = one_review_database_url
    yield client
    app.dependency_overrides.clear()


def new_session(api, previous_token=None):
    response = api.post("/sessions", json={"previous_token": previous_token})
    assert response.status_code == 200
    return response.json()["session_token"]


def ask_ambiguous(api, gemini, token):
    """A question that ends with candidates; returns the request id of its answer."""
    gemini.script.append(asks_for(("find_products", {"query": "Sony XM"})))
    result = stream(api, "/chat", {"question": AMBIGUOUS, "session_token": token})[-1][1]
    assert (result["status"], result["candidates"]) == ("needs_choice", [SONY_XM5, SONY_XM4])
    return result["request_id"]


def choose(api, token, request_id, parent_asin="P1"):
    return api.post("/chat/choice", json={"session_token": token, "request_id": request_id, "parent_asin": parent_asin})


def first_message(gemini, number=-1):
    return gemini.requests[number]["messages"][0].parts[0].text


def test_only_a_hash_of_the_session_token_is_stored(api):
    token = new_session(api)

    with psycopg.connect(api.database_url) as conn:
        stored = [row[0] for row in conn.execute("SELECT session_hash FROM chat_sessions")]
    assert stored == [sessions.hash_token(token)]
    assert token not in stored


def test_a_follow_up_gets_the_earlier_question_and_its_product(api, gemini):
    token = new_session(api)
    api.tools.results["find_products"] = {"status": "matched", "products": [SONY_XM5]}
    gemini.script = [asks_for(("find_products", {"query": "WH-1000XM5"})), says(NOT_ENOUGH), says(NOT_ENOUGH)]

    stream(api, "/chat", {"question": "Is the WH-1000XM5 tight?", "session_token": token})
    stream(api, "/chat", {"question": "What about noise cancellation?", "session_token": token})

    follow_up = first_message(gemini)
    assert "Earlier question in this conversation: Is the WH-1000XM5 tight?" in follow_up
    assert "- P1: Sony WH-1000XM5" in follow_up
    assert "Question: What about noise cancellation?" in follow_up


def test_a_question_without_a_session_has_no_earlier_question(api, gemini):
    gemini.script = [says(NOT_ENOUGH)]

    stream(api, "/chat", {"question": "What about noise cancellation?"})

    assert "Earlier question" not in first_message(gemini)


def test_an_unknown_session_is_rejected_before_the_agent_runs(api, gemini):
    response = api.post("/chat", json={"question": "Is it tight?", "session_token": "made-up"})

    assert (response.status_code, response.json()["detail"]) == (401, SESSION_EXPIRED)
    assert gemini.requests == []


def test_a_click_answers_the_original_question_for_the_chosen_product_only(api, gemini):
    token = new_session(api)
    request_id = ask_ambiguous(api, gemini, token)
    gemini.script = [says(NOT_ENOUGH)]

    events = stream(api, "/chat/choice", {"session_token": token, "request_id": request_id, "parent_asin": "P2"})

    assert events[-1][0] == "result"
    message = first_message(gemini)
    assert f"Question: {AMBIGUOUS}" in message
    assert "- P2: Sony WH-1000XM4" in message and "P1" not in message
    with psycopg.connect(api.database_url) as conn:
        assert conn.execute("SELECT chosen_asin FROM pending_clarifications").fetchone() == ("P2",)


def test_a_second_click_does_not_start_another_run(api, gemini):
    token = new_session(api)
    request_id = ask_ambiguous(api, gemini, token)
    gemini.script = [says(NOT_ENOUGH)]
    stream(api, "/chat/choice", {"session_token": token, "request_id": request_id, "parent_asin": "P1"})
    calls = len(gemini.requests)

    response = choose(api, token, request_id, "P2")

    assert (response.status_code, response.json()["detail"]) == (409, sessions.ALREADY_HANDLED)
    assert len(gemini.requests) == calls


def test_an_old_choice_has_expired(api, gemini):
    token = new_session(api)
    request_id = ask_ambiguous(api, gemini, token)
    with psycopg.connect(api.database_url, autocommit=True) as conn:
        conn.execute("UPDATE pending_clarifications SET expires_at = now() - interval '1 minute'")

    response = choose(api, token, request_id)

    assert (response.status_code, response.json()["detail"]) == (410, sessions.EXPIRED)


@pytest.mark.parametrize("case", ["another conversation", "not a candidate", "unknown request"])
def test_a_click_that_does_not_belong_to_the_choice_is_refused(api, gemini, case):
    token = new_session(api)
    request_id = ask_ambiguous(api, gemini, token)
    click = {
        "another conversation": (new_session(api), request_id, "P1"),
        "not a candidate": (token, request_id, "B0C5ZC7FWR"),
        "unknown request": (token, "0" * 32, "P1"),
    }[case]

    response = choose(api, *click)

    assert (response.status_code, response.json()["detail"]) == (404, sessions.NOT_VALID)
    with psycopg.connect(api.database_url) as conn:
        assert conn.execute("SELECT consumed_at FROM pending_clarifications").fetchone() == (None,)


def test_a_new_question_makes_the_old_buttons_useless(api, gemini):
    token = new_session(api)
    request_id = ask_ambiguous(api, gemini, token)
    gemini.script = [says(NOT_ENOUGH)]
    stream(api, "/chat", {"question": "Is the WH-1000XM5 heavy?", "session_token": token})

    assert choose(api, token, request_id).status_code == 404


def test_a_new_conversation_ends_the_old_one(api, gemini):
    old = new_session(api)
    request_id = ask_ambiguous(api, gemini, old)

    new_session(api, previous_token=old)

    assert choose(api, old, request_id).status_code == 404
    assert api.post("/chat", json={"question": "Is it tight?", "session_token": old}).status_code == 401


def test_of_two_clicks_at_the_same_time_only_one_is_accepted(api, gemini):
    token = new_session(api)
    request_id = ask_ambiguous(api, gemini, token)
    start = threading.Barrier(2)
    outcomes = []

    def click(parent_asin):
        with psycopg.connect(api.database_url, autocommit=True) as conn:
            start.wait()
            try:
                outcomes.append(sessions.claim_choice(conn, sessions.hash_token(token), request_id, parent_asin))
            except sessions.ChoiceError as error:
                outcomes.append(error.status_code)

    threads = [threading.Thread(target=click, args=(asin,)) for asin in ("P1", "P2")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(outcomes) == 2 and outcomes.count(409) == 1  # the other one got the question and product


def test_candidates_that_could_not_be_saved_are_not_shown(api, gemini, monkeypatch):
    def broken(*args):
        raise psycopg.OperationalError("database is down")

    monkeypatch.setattr("backend.api.sessions.save_choice", broken)
    token = new_session(api)
    gemini.script = [asks_for(("find_products", {"query": "Sony XM"}))]

    events = stream(api, "/chat", {"question": AMBIGUOUS, "session_token": token})

    assert [name for name, _ in events] == ["started", "progress", "progress", "error"]
    assert events[-1][1]["message"] == SERVICE_UNAVAILABLE


def test_a_new_conversation_without_the_database_is_a_503(api):
    settings = Settings(_env_file=None, database_url="postgresql://nobody:wrong@127.0.0.1:1/missing")
    app.dependency_overrides[get_settings] = lambda: settings

    response = api.post("/sessions", json={"previous_token": None})

    assert response.status_code == 503
    assert response.json() == {"detail": sessions.UNAVAILABLE}
