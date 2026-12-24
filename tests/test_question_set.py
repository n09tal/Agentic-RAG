from collections import Counter

import pytest
from pydantic import ValidationError

from evals.gold import MIN_QUOTE_REVIEWS
from evals.question_set import EXPECTED_STATUS, SENNHEISER, SONY, Question, load_gold, load_questions

QUESTIONS = load_questions("demo-v1")
GOLD = load_gold("demo-v1")


def test_the_set_has_46_english_questions_of_every_kind_and_3_chinese_ones():
    english = [question for question in QUESTIONS if question.language == "en"]
    assert len(english) == 46
    assert {question.kind for question in english} == set(EXPECTED_STATUS)
    assert len(QUESTIONS) - len(english) == 3


def test_13_english_questions_of_every_kind_are_held_out_for_the_final_run():
    final = [question for question in QUESTIONS if question.split == "final"]
    assert len(final) == 13
    assert {question.language for question in final} == {"en"}
    assert {question.kind for question in final} == set(EXPECTED_STATUS)


def test_no_question_is_asked_twice():
    counts = Counter(question.question.lower() for question in QUESTIONS)
    assert counts.most_common(1)[0][1] == 1


def test_every_question_has_a_gold_answer_from_the_same_snapshot():
    assert GOLD["snapshot_id"] == "demo-v1"
    assert set(GOLD["questions"]) == {question.id for question in QUESTIONS}


@pytest.mark.parametrize("question", [q for q in QUESTIONS if q.kind in ("rate", "compare")], ids=lambda q: q.id)
def test_rate_questions_have_the_counts_of_their_products(question):
    entry = GOLD["questions"][question.id]
    assert list(entry["counts"]) == question.products
    for asin, counts in entry["counts"].items():
        assert counts == GOLD["counts"][asin][question.aspect]
        assert counts["complaint_rate"] == round(counts["negative"] / counts["labeled_reviews"], 4)


@pytest.mark.parametrize("question", [q for q in QUESTIONS if q.kind == "compare"], ids=lambda q: q.id)
def test_compare_questions_expect_the_product_with_the_higher_or_lower_rate(question):
    entry = GOLD["questions"][question.id]
    rates = {asin: counts["complaint_rate"] for asin, counts in entry["counts"].items()}
    pick = max if question.asks == "higher" else min
    assert entry["expected_product"] == pick(rates, key=rates.__getitem__)


def test_quote_questions_have_reviews_on_the_topic_and_no_evidence_questions_have_none():
    for question in QUESTIONS:
        found = GOLD["questions"][question.id].get("keyword_reviews", {})
        if question.kind == "quote":
            assert min(found.values()) >= MIN_QUOTE_REVIEWS, question.id
        if question.kind == "no_evidence":
            assert sum(found.values()) == 0, question.id


def test_names_were_checked_against_find_products():
    for question in QUESTIONS:
        if question.kind in ("ambiguous", "unknown_product"):
            assert GOLD["questions"][question.id]["find_products"] in EXPECTED_STATUS[question.kind]


@pytest.mark.parametrize("change", [
    {"aspect": None},  # a rate question without an aspect
    {"kind": "compare"},  # a comparison of one product
    {"products": ["B000000000"]},  # an unknown product id
    {"keywords": "tight"},  # keywords on a rate question
])
def test_a_question_that_does_not_fit_its_kind_is_rejected(change):
    entry = {"id": "x", "split": "dev", "kind": "rate", "question": "How many complain?", "products": [SONY],
             "aspect": "battery"}
    with pytest.raises(ValidationError):
        Question(**{**entry, **change})


def test_a_comparison_names_both_products():
    question = Question(id="x", split="dev", kind="compare", question="Which?", products=[SONY, SENNHEISER],
                        aspect="comfort", asks="lower")
    assert question.asks == "lower"
