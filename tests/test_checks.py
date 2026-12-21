"""The checks on a finished answer. Every wrong answer here is one that must not reach the user."""

import pytest

from backend.agent.checks import check_answer, separate_citations, split_sentences, stats_summary
from backend.agent.state import ToolRecord

PRODUCTS = {"P1": "Sony WH-1000XM5 Wireless Headphones", "P2": "Sennheiser Momentum 4 Wireless Headphones"}


def stats(product, negative, labeled, mentioned):
    arguments = {"parent_asin": product, "aspect": "comfort"}
    return ToolRecord(tool="get_aspect_stats", arguments=arguments, outcome="ok", ms=1,
                      result={"parent_asin": product, "aspect": "comfort", "negative": negative, "mixed": 2,
                              "positive": 30, "neutral": 1, "mentioned": mentioned, "labeled_reviews": labeled,
                              "total_reviews": labeled, "status": "ok"})


def search(product, *excerpts):
    found = [{"review_id": review_id, "parent_asin": product, "title": "My take", "chunk_text": text}
             for review_id, text in excerpts]
    return ToolRecord(tool="search_reviews", arguments={"parent_asin": product, "query": "tight"}, outcome="ok", ms=1,
                      result={"parent_asin": product, "excerpts": found})


EVIDENCE = [
    stats("P1", 115, 797, 355), stats("P2", 28, 322, 129),
    search("P1", ("r_a1", "I can&#39;t wear it.<br /><br />My head  hurts after 2 hours. 90% of the time it slips.")),
    search("P2", ("r_b1", "They squeeze my ears. Battery lasts forever.")),
]


def check(answer, question="Are they tight?", products=PRODUCTS, evidence=EVIDENCE):
    return check_answer(question, answer, products, evidence)


@pytest.mark.parametrize("answer", [
    'One Sony reviewer says "my head hurts after 2 hours" [r_a1].',
    'A Sony owner writes "I can’t wear it. My head hurts" [r_a1].',
    'A Sony owner says "[m]y head hurts ... it slips" [r_a1].',
    '"They squeeze my ears." [r_b1] That is about the Sennheiser.',
    'Sony: "my head hurts" [r_a1]. Sennheiser: "they squeeze my ears" [r_b1].',
    "For the Sony, 115 of 797 labeled reviews (14.4%) complain about comfort.",
    "Sony has 14.43% and Sennheiser 8.7%.",
    "The rates are 115/797 and 28/322 (14.4% and 8.7%).",
    "Among mentions, 115 of 355 Sony reviews complain (32%).",
    "Based on 1,119 labeled reviews, Sennheiser Momentum 4 reviewers complain less (8.7%).",
    "It slips 90% of the time for one Sony owner [r_a1].",
])
def test_correct_answers_pass(answer):
    checked = check(answer)

    assert checked.problems == []
    assert checked.verified == answer.replace("“", '"').replace("”", '"')
    assert checked.supported


@pytest.mark.parametrize("answer, kind", [
    ("Some find it tight [r_ff].", "citation"),
    ("The Sennheiser hurts after 2 hours [r_a1].", "citation"),
    ('A Sony owner says "my head always hurts" [r_a1].', "quote"),
    ('Sony: "they squeeze my ears" [r_a1]. Sennheiser is fine [r_b1].', "quote"),
    ('"They squeeze my ears" is a common complaint.', "quote"),
    ("Sony has 25% complaints.", "number"),
    ("For the Sony, 115 of 797 reviews (8.7%) complain.", "number"),
    ("The Sennheiser has 115 of 797 complaints.", "number"),
    ("4 of 5 reviewers find it tight [r_a1].", "number"),
    ("I found 6 reviews about a tight fit [r_a1].", "number"),
    ("Yes, they are very comfortable.", "unsupported"),
])
def test_wrong_answers_are_caught(answer, kind):
    assert kind in [problem.kind for problem in check(answer).problems]


def test_a_review_of_a_product_that_is_not_in_question_is_caught():
    only_sony = {"P1": PRODUCTS["P1"]}

    assert [problem.kind for problem in check("Too tight [r_b1].", products=only_sony).problems] == ["citation"]


def test_only_the_failed_sentences_are_left_out():
    checked = check(
        'Sony owners complain [r_a1]. About 60% agree.\n\nOne Sennheiser owner says "they squeeze my ears" [r_b1].'
    )

    assert checked.verified == 'Sony owners complain [r_a1]. One Sennheiser owner says "they squeeze my ears" [r_b1].'
    assert checked.cited_review_ids == ["r_a1", "r_b1"]


def test_a_comparison_of_rates_needs_the_counts_of_both_products():
    question = "Which has a higher complaint rate for comfort?"
    searches_only = EVIDENCE[2:]
    failed = stats("P2", 0, 1, 1).model_copy(update={"outcome": "unavailable", "result": {"error": "down"}})

    def missing(evidence):
        return [problem.message for problem in check("Sony [r_a1].", question, evidence=evidence).problems]

    assert missing(EVIDENCE) == []
    assert "comfort for P1, P2" in missing(searches_only)[0]
    assert "comfort for P2" in missing([EVIDENCE[0], *searches_only])[0]
    assert missing([EVIDENCE[0], failed, *searches_only]) == []


def test_sentences_keep_their_citation_and_join_to_the_same_text():
    text = "Too tight. [r_a1] Good sound!\n- 14.4% complain.\n很紧。[r_b1]但是音质好。"

    assert split_sentences(text) == [
        "Too tight. [r_a1] Good sound!\n", "- 14.4% complain.\n", "很紧。[r_b1]但是音质好。",
    ]


def test_grouped_citations_are_separated():
    assert separate_citations("Tight [r_a1, r_b1].") == "Tight [r_a1] [r_b1]."


def test_stats_summary_gives_the_counts_without_a_model():
    assert stats_summary(PRODUCTS, EVIDENCE) == (
        "Sony WH-1000XM5 Wireless: 115 of 797 labeled reviews complain about comfort (14.4%).\n"
        "Sennheiser Momentum 4: 28 of 322 labeled reviews complain about comfort (8.7%)."
    )
