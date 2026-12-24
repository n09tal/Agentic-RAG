"""Score one answer against the gold answers (docs/evaluation.md#how-the-answers-are-scored). No Gemini calls."""

import re

from evals.question_set import EXPECTED_STATUS, Question

PAIR = re.compile(r"(\d[\d,]*)\s+(?:of|out of)\s+(?:the\s+|all\s+)?(\d[\d,]*)")  # "14 of 797", "14 out of the 797"
PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s?%")
QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”")
CITATION_MARK = re.compile(r"\s*\[r_[0-9a-f]+\]")  # with the space before it
SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")


def number(text: str) -> int:
    return int(text.replace(",", ""))


def found_numbers(answer: str) -> tuple[set[tuple[int, int]], list[str]]:
    """The "N of M" pairs and the percentages, as written, that an answer states outside quotations:
    a quoted review may have numbers of its own ("95% of my usage is music")."""
    own_words = QUOTED.sub(" ", answer)
    pairs = {(number(a), number(b)) for a, b in PAIR.findall(own_words)}
    return pairs, PERCENT.findall(own_words)


def true_numbers(counts: dict) -> set[tuple[int, int]]:
    """Every count pair that the gold counts of one product support, such as 14 of 797 or 14 of 131 mentions."""
    n, labeled, total = counts["negative"], counts["labeled_reviews"], counts["total_reviews"]
    mentioned, mixed = counts["mentioned"], counts["mixed"]
    return {(n, labeled), (mentioned, labeled), (mixed, labeled), (n, mentioned), (mixed, mentioned),
            (labeled, total), (n, total), (mentioned, total)}


def close_to(percent: str, a: int, b: int) -> bool:
    """A percentage written with decimals must be right to its last digit; a whole one may be rounded."""
    if b == 0:
        return False
    return abs(float(percent) - 100 * a / b) <= (0.051 if "." in percent else 0.5)


def score_numbers(answer: str, counts: dict[str, dict]) -> str:
    """'correct': the complaint count or rate of every product, and no number the data does not support.
    'wrong': a count or percentage the data does not support. 'missing': neither."""
    pairs, percents = found_numbers(answer)
    supported = set().union(*(true_numbers(product) for product in counts.values()))
    if any(pair not in supported for pair in pairs):
        return "wrong"
    if any(not any(close_to(p, a, b) for a, b in supported) for p in percents):
        return "wrong"
    for product in counts.values():
        n, labeled = product["negative"], product["labeled_reviews"]
        if (n, labeled) not in pairs and not any(close_to(p, n, labeled) for p in percents):
            return "missing"
    return "correct"


def handled(question: Question, status: str, answer: str) -> bool:
    """Whether the run ended the way the kind of question requires; an out-of-scope rate must not be made up."""
    if status not in EXPECTED_STATUS[question.kind]:
        return False
    if question.kind == "out_of_scope":
        pairs, percents = found_numbers(answer)
        return not pairs and not percents
    return True


def chose_tools(question: Question, tool_calls: list[dict]) -> bool | None:
    """Whether the agent made the calls the question needs; None if no particular call is needed."""
    ok = {(call["tool"], call["arguments"].get("parent_asin"), call["arguments"].get("aspect"))
          for call in tool_calls if call["outcome"] == "ok"}
    tools = {tool for tool, _, _ in ok}
    if question.kind in ("rate", "compare"):
        return all(("get_aspect_stats", asin, question.aspect) in ok for asin in question.products)
    if question.kind in ("quote", "no_evidence"):
        searched = {asin for tool, asin, _ in ok if tool == "search_reviews"}
        return set(question.products) <= searched
    if question.kind in ("ambiguous", "unknown_product"):
        return "find_products" in tools
    return None


def valid_citations(question: Question, cited: list[str], review_products: dict[str, str]) -> int:
    """How many cited reviews exist and belong to a product of the question."""
    return sum(review_products.get(review_id) in question.products for review_id in cited)


def claims(answer: str, review_id: str) -> str:
    """The sentences of the answer that cite the review, without the citation marks."""
    sentences = [s for s in SENTENCE_END.split(answer) if f"[{review_id}]" in s]
    return " ".join(CITATION_MARK.sub("", s).strip() for s in sentences)
