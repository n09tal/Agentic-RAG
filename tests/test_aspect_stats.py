import psycopg
import pytest

from backend.config import Settings
from backend.tools.amazon.aspect_stats import aspect_stats
from db.migrate import migrate
from evals.gold import gold_counts
from ingest.db_writer import INSERT_ASPECT, MARK_LABELED, insert_review, upsert_product

SETTINGS = Settings(_env_file=None, database_url="postgresql://unused", snapshot_id="demo-test",
                    label_version="aspects-test")


class Reviews:
    """Adds test reviews with their labels; ids and source lines are numbered automatically."""

    def __init__(self, conn):
        self.conn, self.count = conn, 0

    def add(self, n, aspects=(), *, status="labeled", parent_asin="P1", snapshot_id="demo-test",
            label_version="aspects-test"):
        for _ in range(n):
            self.count += 1
            review_id = f"r_{self.count:04}"
            insert_review(self.conn, {
                "review_id": review_id, "parent_asin": parent_asin, "asin": parent_asin, "rating": 3,
                "title": "Ok", "body": "Text.", "reviewed_at": "2023-01-01T00:00:00+00:00", "helpful_vote": 0,
                "verified_purchase": True, "review_language": "en", "language_approved": True,
                "snapshot_id": snapshot_id, "source_file": "reviews.jsonl.gz", "source_line": self.count,
            })
            params = {"review_id": review_id, "label_version": label_version}
            if status == "labeled":
                for aspect, sentiment in aspects:
                    self.conn.execute(INSERT_ASPECT, {**params, "aspect": aspect, "sentiment": sentiment,
                                                      "evidence_quote": "Text."})
                self.conn.execute(MARK_LABELED, params)
            elif status == "failed":
                self.conn.execute("UPDATE reviews SET label_status = 'failed' WHERE review_id = %s", (review_id,))


@pytest.fixture
def reviews(fresh_database_url):
    migrate(fresh_database_url)
    with psycopg.connect(fresh_database_url, autocommit=True) as conn:
        for asin in ("P1", "P2"):
            upsert_product(conn, {"parent_asin": asin, "title": asin, "brand": None, "model_number": None,
                                  "category": None, "recorded_price": None})
        yield Reviews(conn)


def stats(reviews, aspect="battery", parent_asin="P1"):
    return aspect_stats(reviews.conn, SETTINGS, parent_asin, aspect)


def test_plan_example_gives_10_of_200_and_10_of_50(reviews):
    reviews.add(10, [("battery", "negative")])
    reviews.add(40, [("battery", "positive")])
    reviews.add(150)

    result = stats(reviews)

    assert (result.total_reviews, result.labeled_reviews, result.mentioned, result.negative) == (200, 200, 50, 10)
    assert (result.complaint_rate, result.complaint_rate_among_mentions) == (0.05, 0.2)
    assert result.status == "ok"


def test_mixed_is_reported_but_not_counted_as_a_complaint(reviews):
    reviews.add(1, [("battery", "mixed"), ("comfort", "negative")])
    reviews.add(1, [("battery", "negative")])
    reviews.add(2)

    result = stats(reviews)

    assert (result.mentioned, result.negative, result.mixed) == (2, 1, 1)
    assert result.complaint_rate == 0.25
    assert stats(reviews, "comfort").negative == 1


def test_unlabeled_and_failed_reviews_stay_out_of_the_denominators(reviews):
    reviews.add(2, [("battery", "negative")])
    reviews.add(4)
    reviews.add(3, status="unlabeled")
    reviews.add(1, status="failed")

    result = stats(reviews)

    assert (result.total_reviews, result.labeled_reviews, result.negative) == (10, 6, 2)
    assert result.complaint_rate == 0.3333
    assert result.status == "partial_coverage"


def test_other_products_snapshots_and_label_versions_are_not_counted(reviews):
    reviews.add(1, [("battery", "positive")])
    reviews.add(1, [("battery", "negative")], parent_asin="P2")
    reviews.add(1, [("battery", "negative")], snapshot_id="speed-test")
    reviews.add(1, [("battery", "negative")], label_version="aspects-old")

    result = stats(reviews)

    assert (result.total_reviews, result.labeled_reviews, result.negative) == (2, 1, 0)
    assert result.status == "partial_coverage"


def test_no_labeled_reviews_means_insufficient_data(reviews):
    reviews.add(3, status="unlabeled")

    for result in (stats(reviews), stats(reviews, parent_asin="P404")):
        assert result.status == "insufficient_data"
        assert result.complaint_rate is None
        assert result.complaint_rate_among_mentions is None


def test_unknown_aspect_is_rejected(reviews):
    with pytest.raises(ValueError, match="aspect must be one of"):
        stats(reviews, "price")


def test_the_independent_gold_query_counts_the_same(reviews):
    reviews.add(3, [("battery", "negative"), ("comfort", "mixed")])
    reviews.add(2, [("battery", "mixed")])
    reviews.add(4, [("battery", "positive"), ("noise_cancellation", "negative")])
    reviews.add(5)
    reviews.add(2, status="unlabeled")
    reviews.add(1, status="failed")
    reviews.add(2, [("battery", "negative")], parent_asin="P2")
    reviews.add(1, [("battery", "negative")], snapshot_id="speed-test")
    reviews.add(1, [("battery", "negative")], label_version="aspects-old")

    for aspect in ("battery", "noise_cancellation", "comfort"):
        tool = stats(reviews, aspect)
        gold = gold_counts(reviews.conn, SETTINGS, "P1", aspect)
        fields = ("total_reviews", "labeled_reviews", "mentioned", "negative", "mixed", "complaint_rate")
        assert {field: getattr(tool, field) for field in fields} == gold, aspect
