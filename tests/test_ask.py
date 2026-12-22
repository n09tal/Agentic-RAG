import json

import pytest
from fastapi.testclient import TestClient

from backend.api.main import app
from backend.api.reviews import get_connection
from backend.config import Settings, get_settings
from backend.llm import MissingApiKeyError
from backend.plain_rag import NOT_ENOUGH_MESSAGE, Answer, RunInfo, answer_question, build_prompt
from backend.tools.amazon.search_reviews import ReviewHit
from db.migrate import migrate
from evals.plain_rag_examples import run_entry

SETTINGS = Settings(_env_file=None, database_url="postgresql://unused")
client = TestClient(app)


def hit(review_id: str, text: str = "Too tight.<br />Hurts after an hour &amp; more.") -> ReviewHit:
    return ReviewHit(chunk_id=f"{review_id}:1", review_id=review_id, parent_asin="P1", rating=2, title="Meh",
                     char_start=0, char_end=len(text), chunk_text=text, similarity=0.8)


HITS = [hit("r_aa"), hit("r_bb")]
RUN = RunInfo(model=SETTINGS.gemini_model, embedding_model="gemini-embedding-2", top_k=5, snapshot_id="demo-v1")


@pytest.fixture
def fake_rag(monkeypatch):
    """Replace search and Gemini; set `reply` to choose what the model answers."""
    calls = {"reply": "", "prompts": []}

    def fake_generate(settings, prompt):
        calls["prompts"].append(prompt)
        return calls["reply"]

    monkeypatch.setattr("backend.plain_rag.embed_question", lambda settings, question: [0.0])
    monkeypatch.setattr("backend.plain_rag.search_reviews", lambda *args: calls.get("hits", HITS))
    monkeypatch.setattr("backend.plain_rag.generate_text", fake_generate)
    return calls


def test_prompt_lists_plain_text_excerpts_with_their_ids():
    prompt = build_prompt("Is it tight?", HITS)

    assert "[r_aa] (2 stars) Too tight. Hurts after an hour & more." in prompt
    assert "<br" not in prompt
    assert "Question: Is it tight?" in prompt


def test_answer_cites_only_retrieved_reviews(fake_rag):
    fake_rag["reply"] = "It gets tight [r_aa] [r_ff]. Some find it fine [r_bb] [r_aa]."

    result = answer_question(None, SETTINGS, "Is it tight?", "P1")

    assert result.answer == "It gets tight [r_aa]. Some find it fine [r_bb] [r_aa]."
    assert result.cited_review_ids == ["r_aa", "r_bb"]
    assert result.sources == HITS
    assert result.run == RUN


@pytest.mark.parametrize("reply", ["NOT_ENOUGH_EVIDENCE", "It is tight.", "It is tight [r_ff]."])
def test_answer_without_valid_citations_says_there_is_not_enough_evidence(fake_rag, reply):
    fake_rag["reply"] = reply

    result = answer_question(None, SETTINGS, "Is it tight?", "P1")

    assert result.answer == NOT_ENOUGH_MESSAGE
    assert result.cited_review_ids == []
    assert result.sources == HITS


def test_model_is_not_called_when_nothing_was_found(fake_rag):
    fake_rag["hits"] = []

    result = answer_question(None, SETTINGS, "Is it tight?", "P404")

    assert result.answer == NOT_ENOUGH_MESSAGE
    assert fake_rag["prompts"] == []


@pytest.fixture
def api(fresh_database_url, monkeypatch):
    """Questions are counted in question_log, so the endpoint needs a migrated database."""
    migrate(fresh_database_url)
    settings = SETTINGS.model_copy(update={"database_url": fresh_database_url})
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_connection] = lambda: None
    yield monkeypatch
    app.dependency_overrides.clear()


def test_ask_returns_the_answer(api):
    answer = Answer(answer="Tight [r_aa].", cited_review_ids=["r_aa"], sources=[HITS[0]], run=RUN)
    api.setattr("backend.api.ask.answer_question", lambda conn, settings, question, parent_asin: answer)

    response = client.post("/ask", json={"question": "  Is it tight?  ", "parent_asin": "P1"})

    assert response.status_code == 200
    assert response.json()["cited_review_ids"] == ["r_aa"]


@pytest.mark.parametrize("question", ["", "  ?  ", "x" * 501])
def test_ask_rejects_empty_or_huge_questions(api, question):
    response = client.post("/ask", json={"question": question, "parent_asin": "P1"})

    assert response.status_code == 422


def test_ask_returns_503_when_the_model_is_unavailable(api):
    def fail(*args):
        raise MissingApiKeyError("GEMINI_API_KEY is not set.")

    api.setattr("backend.api.ask.answer_question", fail)

    response = client.post("/ask", json={"question": "Is it tight?", "parent_asin": "P1"})

    assert response.status_code == 503


def test_frontend_may_post_questions():
    response = client.options("/ask", headers={
        "Origin": "http://localhost:3000",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"


def test_saved_run_keeps_ids_and_settings_but_no_review_text():
    answer = Answer(answer="It is too tight [r_aa].", cited_review_ids=["r_aa"], sources=[HITS[0]], run=RUN)

    entry = run_entry("answered", "Is it tight?", "P1", answer)

    assert entry["status"] == "answered"
    assert entry["retrieved"] == [{"chunk_id": "r_aa:1", "similarity": 0.8}]
    assert entry["run"]["top_k"] == 5
    assert "too tight" not in json.dumps(entry).lower()