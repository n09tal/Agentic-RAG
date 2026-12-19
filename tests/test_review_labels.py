import psycopg
import pytest

from db.migrate import migrate
from evals.review_labels import CANDIDATES, ask, entry, pick_sample, summarize
from ingest.db_writer import INSERT_ASPECT, MARK_LABELED, insert_review, upsert_product

VERSION = "aspects-test"


def label(conn, review_id, line, aspects):
    insert_review(conn, {
        "review_id": review_id, "parent_asin": "P1", "asin": "P1", "rating": 3, "title": "Ok", "body": "Text.",
        "reviewed_at": "2023-01-01T00:00:00+00:00", "helpful_vote": 0, "verified_purchase": True,
        "review_language": "en", "language_approved": True, "snapshot_id": "demo-test",
        "source_file": "reviews.jsonl.gz", "source_line": line,
    })
    params = {"review_id": review_id, "label_version": VERSION}
    for aspect, sentiment in aspects:
        conn.execute(INSERT_ASPECT, {**params, "aspect": aspect, "sentiment": sentiment, "evidence_quote": "Text."})
    conn.execute(MARK_LABELED, params)


@pytest.fixture
def db(fresh_database_url):
    migrate(fresh_database_url)
    with psycopg.connect(fresh_database_url, autocommit=True) as conn:
        upsert_product(conn, {"parent_asin": "P1", "title": "P1", "brand": None, "model_number": None,
                              "category": None, "recorded_price": None})
        yield conn


def test_candidates_mark_split_reviews_and_reviews_without_aspects(db):
    label(db, "r_split", 1, [("battery", "positive"), ("comfort", "negative")])
    label(db, "r_praise", 2, [("battery", "positive"), ("comfort", "positive")])
    label(db, "r_none", 3, [])

    rows = {review_id: (aspects, split) for review_id, aspects, split in db.execute(CANDIDATES, ("demo-test", VERSION))}

    assert rows == {"r_split": (2, True), "r_praise": (2, False), "r_none": (0, False)}


def test_sample_starts_with_split_and_no_aspect_reviews_and_has_no_duplicates():
    candidates = [(f"r_{i:02}", i % 3, i % 7 == 0) for i in range(60)]

    sample = pick_sample(candidates)

    assert len(sample) == len(set(sample)) == 30
    assert sample[:5] == ["r_00", "r_07", "r_14", "r_21", "r_28"]
    assert sample[5:10] == ["r_03", "r_06", "r_09", "r_12", "r_15"]


def test_saved_entry_has_no_quotes_and_accuracy_is_counted():
    labels = [("comfort", "negative", "they squeeze my head")]
    entries = [entry("r_1", labels, "correct", ""), entry("r_2", labels, "wrong", "comfort should be mixed")]

    assert entries[0] == {"review_id": "r_1", "labels": [{"aspect": "comfort", "sentiment": "negative"}],
                          "verdict": "correct", "note": ""}
    assert summarize(entries) == {"reviewed": 2, "correct": 1, "accuracy": 0.5}


def test_ask_repeats_until_y_or_n_and_takes_a_note(monkeypatch):
    answers = iter(["maybe", "N", "battery missing"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    assert ask() == ("wrong", "battery missing")