import pytest

from evals.compare_systems import main, summarize, write_sheet
from evals.question_set import SENNHEISER, SONY, Question, load_gold
from evals.scoring import chose_tools, claims, handled, score_numbers, valid_citations

GOLD = load_gold("demo-v1")
SONY_BATTERY = {SONY: GOLD["counts"][SONY]["battery"]}  # 14 of 797 complain, 131 mention it
BOTH_BATTERY = {**SONY_BATTERY, SENNHEISER: GOLD["counts"][SENNHEISER]["battery"]}  # and 13 of 322


def question(kind, products=(SONY,), **fields):
    defaults = {"rate": {"aspect": "battery"}, "compare": {"aspect": "battery", "asks": "higher"},
                "quote": {"keywords": "tight"}, "no_evidence": {"keywords": "camera"},
                "ambiguous": {"name": "Sony"}, "unknown_product": {"name": "Bose"}}.get(kind, {})
    return Question(id="x", split="dev", kind=kind, question="?", products=list(products), **{**defaults, **fields})


@pytest.mark.parametrize("answer", [
    "14 of 797 labeled reviews complain about battery life.",
    "About 1.8% of reviews complain about the battery.",
    "1.76% complain (14 out of the 797 labeled reviews); 131 of 797 mention it.",
    "Roughly 2% of reviewers complain.",
])
def test_the_right_count_or_rate_is_correct(answer):
    assert score_numbers(answer, SONY_BATTERY) == "correct"


@pytest.mark.parametrize("answer", [
    "2 of 5 reviewers complain about the battery.",  # counted from a few search results
    "14 of 797 complain, which is 3.5%.",
    "14 of 800 reviews complain.",
])
def test_a_number_the_data_does_not_support_is_wrong(answer):
    assert score_numbers(answer, SONY_BATTERY) == "wrong"


def test_no_numbers_or_only_one_product_of_two_is_missing():
    assert score_numbers("Some reviewers complain about the battery [r_1].", SONY_BATTERY) == "missing"
    assert score_numbers("The Sony has 14 of 797 complaints.", BOTH_BATTERY) == "missing"
    assert score_numbers("Sony: 14 of 797 (1.8%). Sennheiser: 13 of 322 (4.0%).", BOTH_BATTERY) == "correct"


def test_numbers_inside_a_quoted_review_are_not_the_answers_numbers():
    answer = 'Sony: 14 of 797. One reviewer wrote "it lost 30% in an hour" [r_1].'
    assert score_numbers(answer, SONY_BATTERY) == "correct"


def test_handling_follows_the_kind_of_question():
    assert handled(question("ambiguous", ()), "needs_choice", "Which one?")
    assert not handled(question("ambiguous", ()), "answered", "The Sony is comfortable.")
    assert handled(question("no_evidence"), "not_enough_evidence", "The reviews do not say.")
    assert handled(question("out_of_scope"), "answered", "Price is not labeled, but some reviews say it is expensive.")
    assert not handled(question("out_of_scope"), "answered", "12% complain about the price.")


def test_the_agent_must_get_the_counts_of_every_product_it_compares():
    calls = [{"tool": "get_aspect_stats", "arguments": {"parent_asin": SONY, "aspect": "battery"}, "outcome": "ok"},
             {"tool": "get_aspect_stats", "arguments": {"parent_asin": SENNHEISER, "aspect": "battery"},
              "outcome": "error"}]
    compare = question("compare", (SONY, SENNHEISER))
    assert chose_tools(compare, calls) is False
    calls[1]["outcome"] = "ok"
    assert chose_tools(compare, calls) is True
    assert chose_tools(question("out_of_scope"), calls) is None


def test_a_citation_of_another_products_review_is_not_valid():
    reviews = {"r_1": SONY, "r_2": SENNHEISER}
    assert valid_citations(question("quote"), ["r_1", "r_2", "r_404"], reviews) == 1


def test_claims_are_the_sentences_that_cite_the_review():
    answer = "It is tight [r_1]. The battery lasts [r_2]. Some say it hurts [r_1] [r_2]."
    assert claims(answer, "r_1") == "It is tight. Some say it hurts."


def row(item="citation", review_id="r_1", **fields):
    return {"id": "q01", "system": "agent", "item": item, "review_id": review_id, "kind": "quote", "question": "?",
            "expected": "", "claim": "It is tight.", "excerpt": "Tight.", **fields}


def test_the_sheet_keeps_judgments_already_made(tmp_path):
    sheet = tmp_path / "review.csv"
    write_sheet(sheet, [row(), row(review_id="r_2")])
    text = sheet.read_text(encoding="utf-8-sig").replace("Tight.,,", "Tight.,Supported,fits", 1)
    sheet.write_text(text, encoding="utf-8-sig")

    judged = write_sheet(sheet, [row(), row(review_id="r_2"), row(review_id="r_3")])

    assert [(key[3], value["verdict"], value["reason"]) for key, value in judged.items()] == [("r_1", "supported", "fits")]


def test_an_unknown_verdict_is_rejected(tmp_path):
    sheet = tmp_path / "review.csv"
    write_sheet(sheet, [row()])
    sheet.write_text(sheet.read_text(encoding="utf-8-sig").replace("Tight.,,", "Tight.,maybe,"), encoding="utf-8-sig")
    with pytest.raises(SystemExit):
        write_sheet(sheet, [row()])


def test_the_summary_gives_every_rate_with_its_counts():
    scores = [
        {"system": "agent", "kind": "rate", "handled": True, "numbers": "correct", "chose_tools": True,
         "citations": 0, "valid_citations": 0, "seconds": 10.0, "gemini_requests": 4},
        {"system": "agent", "kind": "quote", "handled": False, "numbers": None, "chose_tools": True,
         "citations": 2, "valid_citations": 2, "seconds": 20.0, "gemini_requests": 6},
    ]
    judged = {("q01", "agent", "citation", "r_1"): row(verdict="supported")}

    agent = summarize(scores, judged)["agent"]

    assert agent["handled_all"] == "1/2 (50%)"
    assert agent["numbers_correct"] == "1/1 (100%)"
    assert agent["supported_citations"] == "1/1 (100%)"
    assert agent["conclusions_right"] == "n/a"
    assert agent["median_seconds"] == 15.0


def test_answers_are_never_written_inside_the_repository(monkeypatch):
    monkeypatch.setattr("sys.argv", ["compare_systems", "score", "--split", "dev", "--runs-dir", "evals"])
    with pytest.raises(SystemExit, match="outside the repository"):
        main()
