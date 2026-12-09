import json
from pathlib import Path

import psycopg
import pytest

from db.migrate import migrate
from ingest.chunk_reviews import MAX_CHARS, ChunkingError, chunk_ranges, chunk_snapshot
from ingest.db_writer import insert_chunks, insert_review, review_row, upsert_product

R17 = json.loads((Path(__file__).parent / "fixtures" / "r17.json").read_text(encoding="utf-8"))
R17_ID = R17["review"]["review_id"]
R17_BODY = R17["review"]["text"]


def assert_valid_chunks(body: str, ranges: list[tuple[int, int]]) -> None:
    previous_end = 0
    for start, end in ranges:
        text = body[start:end]
        assert previous_end <= start < end, "chunks must be ordered and must not overlap"
        assert end - start <= MAX_CHARS
        assert text == text.strip()
        assert not text.lower().startswith("<br") and not text.endswith("/>")
        previous_end = end


def test_short_review_stays_whole_without_surrounding_whitespace():
    body = "  Great sound, tight fit.  \n"
    assert chunk_ranges(body) == [(2, 25)]
    assert chunk_ranges("   ") == []


def test_short_review_with_line_breaks_is_not_split():
    body = "Good sound.<br /><br />Battery is weak."
    assert chunk_ranges(body) == [(0, len(body))]


def test_r17_reproduces_the_db01_chunks():
    assert chunk_ranges(R17_BODY) == [tuple(span) for span in R17["chunk_ranges"]]


def test_long_paragraph_is_split_at_sentence_ends():
    body = " ".join(f"Sentence {i} says the battery lasts long." for i in range(60))
    ranges = chunk_ranges(body)

    assert len(ranges) > 1
    assert_valid_chunks(body, ranges)
    assert all(body[start:end].endswith(".") for start, end in ranges)


def test_text_without_punctuation_is_cut_at_spaces_and_loses_nothing():
    body = "word " * 500
    ranges = chunk_ranges(body)

    assert_valid_chunks(body, ranges)
    assert " ".join(body[start:end] for start, end in ranges).split() == body.split()


def test_short_paragraph_is_merged_into_its_neighbour():
    paragraph = ("Battery lasts all week. " * 21).strip()
    body = f"{paragraph}<br /><br />Short tail.<br /><br />{paragraph}"
    ranges = chunk_ranges(body)

    assert len(ranges) == 2
    assert body[slice(*ranges[0])].endswith("Short tail.")
    assert_valid_chunks(body, ranges)


@pytest.fixture
def db(fresh_database_url):
    migrate(fresh_database_url)
    with psycopg.connect(fresh_database_url, autocommit=True) as conn:
        upsert_product(conn, R17["product"])
        insert_review(conn, review_row(R17["review"]))
        yield conn


def test_chunking_twice_inserts_nothing_new_and_keeps_text_verbatim(db):
    first = chunk_snapshot(db, "demo-v1")
    second = chunk_snapshot(db, "demo-v1")

    assert (first["inserted"], second["inserted"], second["skipped"]) == (3, 0, 3)
    rows = db.execute(
        "SELECT char_start, char_end, chunk_text, embedding FROM review_chunks ORDER BY chunk_no"
    ).fetchall()
    assert [(start, end) for start, end, _, _ in rows] == [tuple(span) for span in R17["chunk_ranges"]]
    assert all(text == R17_BODY[start:end] for start, end, text, _ in rows)
    assert all(embedding is None for *_, embedding in rows)


def test_existing_chunks_with_different_ranges_are_rejected(db):
    insert_chunks(db, R17_ID, R17_BODY, [[0, 100]])

    with pytest.raises(ChunkingError, match="already have different chunks"):
        chunk_snapshot(db, "demo-v1")

    assert db.execute("SELECT count(*) FROM review_chunks").fetchone()[0] == 1