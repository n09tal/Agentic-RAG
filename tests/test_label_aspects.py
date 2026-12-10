import re

import psycopg
import pytest
from google.genai import errors

from db.migrate import migrate
from ingest.db_writer import insert_review, upsert_product
from ingest.label_aspects import LabelBatch, LabelingError, build_prompt, label_snapshot, status_counts

VERSION = "aspects-test"
BODIES = {
    "r_mixed": "Battery lasts all week.<br />But they squeeze my head after an hour.",
    "r_none": "Arrived quickly, nice box.",
    "r_bad_quote": "Noise cancelling is great.",
}


def add_review(conn, review_id, line):
    insert_review(conn, {
        "review_id": review_id, "parent_asin": "P1", "asin": "P1", "rating": 3, "title": "Ok",
        "body": BODIES[review_id], "reviewed_at": "2023-01-01T00:00:00+00:00", "helpful_vote": 0,
        "verified_purchase": True, "review_language": "en", "language_approved": True,
        "snapshot_id": "demo-test", "source_file": "reviews.jsonl.gz", "source_line": line,
    })


GOOD_ANSWERS = {
    "r_mixed": [
        {"aspect": "battery", "sentiment": "positive", "evidence_quote": "Battery lasts all week."},
        {"aspect": "comfort", "sentiment": "negative", "evidence_quote": "they squeeze my head after an hour"},
    ],
    "r_none": [],
    "r_bad_quote": [
        {"aspect": "noise_cancellation", "sentiment": "positive", "evidence_quote": "ANC is the best ever"},
    ],
}


class FakeGemini:
    """Answers with the labels in `answers` for every review id found in the prompt."""

    def __init__(self, answers, fail_on_call=None):
        self.answers, self.fail_on_call, self.prompts = answers, fail_on_call, []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        if len(self.prompts) == self.fail_on_call:
            raise errors.APIError(429, {"error": {"code": 429, "message": "quota", "status": "ERROR"}})
        ids = re.findall(r'<review id="(\w+)">', prompt)
        return LabelBatch.model_validate(
            {"reviews": [{"review_id": i, "aspects": self.answers[i]} for i in ids if i in self.answers]}
        )


@pytest.fixture
def db(fresh_database_url):
    migrate(fresh_database_url)
    with psycopg.connect(fresh_database_url, autocommit=True) as conn:
        upsert_product(conn, {"parent_asin": "P1", "title": "P1", "brand": None, "model_number": None,
                              "category": None, "recorded_price": None})
        for line, review_id in enumerate(BODIES, start=1):
            add_review(conn, review_id, line)
        yield conn


def aspects(conn):
    return conn.execute(
        "SELECT review_id, aspect, sentiment FROM review_aspects WHERE label_version = %s ORDER BY 1, 2", (VERSION,)
    ).fetchall()


def test_prompt_gives_each_review_id_with_plain_text():
    prompt = build_prompt([("r_1", "Too &amp; tight", "Line one.<br /><br />Line two.")])

    assert '<review id="r_1">\nTitle: Too & tight\nText: Line one.\nLine two.\n</review>' in prompt


def test_checked_labels_are_saved_and_a_review_can_mention_nothing(db):
    counts = label_snapshot(db, "demo-test", FakeGemini(GOOD_ANSWERS), VERSION, sleep=lambda s: None)

    assert aspects(db) == [("r_mixed", "battery", "positive"), ("r_mixed", "comfort", "negative")]
    assert counts == {"labeled": 2, "failed": 1}
    status = dict(db.execute("SELECT review_id, label_status FROM reviews").fetchall())
    assert status == {"r_mixed": "labeled", "r_none": "labeled", "r_bad_quote": "failed"}


def test_failed_and_missing_reviews_are_retried_but_labeled_ones_are_not_sent_again(db):
    label_snapshot(db, "demo-test", FakeGemini({"r_none": []}), VERSION, sleep=lambda s: None)
    assert status_counts(db, "demo-test") == {"labeled": 1, "failed": 2}

    fixed = {**GOOD_ANSWERS, "r_bad_quote": [
        {"aspect": "noise_cancellation", "sentiment": "positive", "evidence_quote": "Noise cancelling is great."},
    ]}
    gemini = FakeGemini(fixed)
    counts = label_snapshot(db, "demo-test", gemini, VERSION, sleep=lambda s: None)

    assert counts == {"labeled": 3}
    assert 'id="r_none"' not in gemini.prompts[0]


def test_repeated_aspect_fails_the_review(db):
    twice = {"r_none": [
        {"aspect": "comfort", "sentiment": "positive", "evidence_quote": "nice box"},
        {"aspect": "comfort", "sentiment": "negative", "evidence_quote": "nice box"},
    ]}
    label_snapshot(db, "demo-test", FakeGemini(twice), VERSION, sleep=lambda s: None)

    assert db.execute("SELECT label_status FROM reviews WHERE review_id = 'r_none'").fetchone()[0] == "failed"
    assert aspects(db) == []


def test_a_quota_error_stops_the_run_and_keeps_saved_batches(db, monkeypatch):
    monkeypatch.setattr("ingest.label_aspects.BATCH_SIZE", 1)

    with pytest.raises(errors.APIError):
        label_snapshot(db, "demo-test", FakeGemini(GOOD_ANSWERS, fail_on_call=2), VERSION, sleep=lambda s: None)

    assert status_counts(db, "demo-test") == {"failed": 1, "unlabeled": 2}


def test_another_label_version_is_rejected(db):
    label_snapshot(db, "demo-test", FakeGemini(GOOD_ANSWERS), VERSION, sleep=lambda s: None)

    with pytest.raises(LabelingError, match="cannot be mixed"):
        label_snapshot(db, "demo-test", FakeGemini(GOOD_ANSWERS), "aspects-v2", sleep=lambda s: None)