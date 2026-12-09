import json
from pathlib import Path

import psycopg
import pytest
from google.genai import errors

from db.migrate import migrate
from ingest import embed_chunks
from ingest.chunk_reviews import chunk_snapshot
from ingest.db_writer import insert_review, review_row, upsert_product
from ingest.embed_chunks import EmbeddingError, embed_snapshot, embed_with_retry, embedding_input, progress

R17 = json.loads((Path(__file__).parent / "fixtures" / "r17.json").read_text(encoding="utf-8"))
MODEL = "test-model"


class FakeGemini:
    """Stands in for the API: records what was sent and can fail on chosen calls."""

    def __init__(self, failures=()):
        self.failures = dict(failures)
        self.calls = []

    def __call__(self, texts):
        self.calls.append(texts)
        if error := self.failures.get(len(self.calls)):
            raise error
        return [[1.0] * 1536 for _ in texts]


def api_error(code, message="busy"):
    return errors.APIError(code, {"error": {"code": code, "message": message, "status": "ERROR"}})


@pytest.fixture
def db(fresh_database_url):
    migrate(fresh_database_url)
    with psycopg.connect(fresh_database_url, autocommit=True) as conn:
        upsert_product(conn, R17["product"])
        insert_review(conn, review_row(R17["review"]))
        chunk_snapshot(conn, "demo-v1")
        yield conn


def test_embedding_input_adds_the_title_and_removes_html():
    assert embedding_input("Good &amp; light", "Nice.<br /><br />It&#39;s loud.") == (
        "title: Good & light | text: Nice.\nIt's loud."
    )


def test_temporary_errors_are_retried():
    gemini, waits = FakeGemini({1: api_error(429), 2: api_error(503)}), []

    assert len(embed_with_retry(gemini, ["a"], waits.append)) == 1
    assert waits == [30, 60]


@pytest.mark.parametrize("error", [api_error(400), api_error(429, "EmbedRequestsPerDayPerProject")])
def test_permanent_errors_and_the_daily_quota_stop_at_once(error):
    gemini, waits = FakeGemini({1: error}), []

    with pytest.raises(errors.APIError):
        embed_with_retry(gemini, ["a"], waits.append)
    assert waits == []


def test_embedded_chunks_are_never_sent_again(db):
    gemini = FakeGemini()

    assert embed_snapshot(db, "demo-v1", gemini, MODEL) == 3
    assert embed_snapshot(db, "demo-v1", gemini, MODEL) == 0
    assert len(gemini.calls) == 1
    assert progress(db, "demo-v1") == (3, 3)


def test_an_interrupted_run_keeps_its_work_and_resumes(db, monkeypatch):
    monkeypatch.setattr(embed_chunks, "BATCH_SIZE", 1)
    gemini = FakeGemini({2: api_error(400)})

    with pytest.raises(errors.APIError):
        embed_snapshot(db, "demo-v1", gemini, MODEL, sleep=lambda _: None)
    assert progress(db, "demo-v1") == (1, 3)

    assert embed_snapshot(db, "demo-v1", gemini, MODEL, sleep=lambda _: None) == 2
    assert progress(db, "demo-v1") == (3, 3)


def test_a_wrong_number_of_vectors_saves_nothing(db):
    with pytest.raises(EmbeddingError, match="Sent 3 texts but received 1"):
        embed_snapshot(db, "demo-v1", lambda texts: [[1.0] * 1536], MODEL)
    assert progress(db, "demo-v1") == (0, 3)


def test_vectors_of_different_models_are_not_mixed(db):
    embed_snapshot(db, "demo-v1", FakeGemini(), MODEL, limit=1)

    with pytest.raises(EmbeddingError, match="cannot be mixed"):
        embed_snapshot(db, "demo-v1", FakeGemini(), "another-model")


def test_unchunked_snapshot_is_rejected(db):
    with pytest.raises(EmbeddingError, match="Run ingest.chunk_reviews first"):
        embed_snapshot(db, "demo-missing", FakeGemini(), MODEL)