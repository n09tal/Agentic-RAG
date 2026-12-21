"""Check an answer against the tool results it was written from. No model is involved.

- A cited review must have been found by search_reviews, and must be about the product the sentence names.
- A quote must be in a review cited next to it, word for word.
- A percentage or a count must follow from the counts of get_aspect_stats.
- A question about rates needs the counts of every product it compares.

Not checked: whether a paraphrase is a fair summary of the review it cites.
"""

import html
import re
from typing import Literal, NamedTuple

from pydantic import BaseModel

from backend.agent.state import ToolRecord
from ingest.chunk_reviews import PARAGRAPH_BREAK

REVIEW_ID = re.compile(r"r_[0-9a-f]+")
CITATION = re.compile(r"\[\s*(r_[0-9a-f]+(?:\s*[,;]\s*r_[0-9a-f]+)*)\s*\]")
QUOTE = re.compile(r'"([^"\n]+)"|“([^”\n]+)”')
HELD_QUOTE = re.compile(r"\x00(\d+)\x00")
# A citation after the full stop still belongs to the sentence before it.
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?!\[r_)|(?<=[。！？])(?!\s*\[r_)|\n+")
PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*[%％]")
COUNT_OF = re.compile(r"(?<![\w.,-])(\d[\d,]*)\s*(?:out of|of|/)\s*(?:the\s+|all\s+)?(\d[\d,]*)")
REVIEW_COUNT = re.compile(
    r"(?<![\w.,-])(\d[\d,]*)\s+(?:(?!stars?\b)\w+\s+)?(?:reviews|reviewers|complaints)\b", re.IGNORECASE
)
MIN_QUOTE_WORDS = 3  # shorter ones are usually a term, not a quote

RATE_QUESTION = re.compile(
    r"%|\b(percent|percentage|rates?|how (many|often|common)|(more|fewer|most|fewest) complaints)\b", re.IGNORECASE
)
COMPARISON = re.compile(r"\b(which|compare|both|higher|lower|more|fewer|than|versus|vs)\b", re.IGNORECASE)
ASPECT_WORDS = {
    "battery": re.compile(r"\b(battery|charg\w*)\b", re.IGNORECASE),
    "noise_cancellation": re.compile(r"\b(nois\w*|anc)\b", re.IGNORECASE),
    "comfort": re.compile(r"\b(comfort\w*|uncomfortable|fit|tight\w*)\b", re.IGNORECASE),
}


class Problem(BaseModel):
    kind: Literal["citation", "quote", "number", "missing_stats", "unsupported"]
    message: str


class Review(NamedTuple):
    parent_asin: str
    text: str


class Checked(BaseModel):
    problems: list[Problem]
    verified: str  # the answer without the sentences that failed
    cited_review_ids: list[str]  # of the verified text
    supported: bool  # the verified text cites a review or gives a checked number


class Facts:
    """The tool results of one run, arranged for looking things up."""

    def __init__(self, products: dict[str, str], evidence: list[ToolRecord]):
        self.products = products
        succeeded = [record for record in evidence if record.outcome == "ok"]
        self.stats = [record.result for record in succeeded if record.tool == "get_aspect_stats"]
        self.reviews: dict[str, Review] = {}
        for record in succeeded:
            if record.tool == "search_reviews":
                for excerpt in record.result["excerpts"]:
                    known = self.reviews.get(excerpt["review_id"])
                    text = f"{known.text if known else excerpt['title']}\n{excerpt['chunk_text']}"
                    self.reviews[excerpt["review_id"]] = Review(excerpt["parent_asin"], plain(text))

    def without_names(self, sentence: str) -> str:
        """Drop names with a number in them, so that "Momentum 4 reviews" is not read as a count."""
        for title in self.products.values():
            start = title.split()[:4]
            for before, word in zip(start, start[1:]):
                if any(char.isdigit() for char in word):
                    sentence = re.sub(rf"{re.escape(before)}\s+{re.escape(word)}", "", sentence, flags=re.IGNORECASE)
        return sentence

    def named_in(self, sentence: str) -> list[str]:
        """Products that the sentence mentions, by a word that only their title starts with."""
        starts = {product: set(words(title)[:2]) for product, title in self.products.items()}
        said = set(words(sentence))
        named = []
        for product, start in starts.items():
            others = set().union(*(start for other, start in starts.items() if other != product))
            if (start - others) & said:
                named.append(product)
        return named


def words(text: str) -> list[str]:
    return re.findall(r"[\w-]+", text.lower())


def plain(text: str) -> str:
    """Review text and quotes in one form: no HTML, one kind of quotation mark, single spaces, lower case."""
    text = html.unescape(PARAGRAPH_BREAK.sub(" ", text))
    return " ".join(re.sub("[‘’]", "'", re.sub("[“”]", '"', text)).lower().split())


def number(text: str) -> int:
    return int(text.replace(",", ""))


def is_in(quote: str, review: str) -> bool:
    """True if the review contains the quote. Allows '[m]y head' and parts left out with '...'."""
    quote = re.sub(r"\[(\w+)\]", r"\1", plain(quote))
    position = 0
    for part in re.split(r"\[?(?:\.\.\.|…)\]?", quote):
        part = part.strip(" .,;:!?")
        found = review.find(part, position)
        if found < 0:
            return False
        position = found + len(part)
    return True


def split_sentences(text: str) -> list[str]:
    """Pieces that join to the original text again."""
    pieces, start = [], 0
    for end in SENTENCE_END.finditer(text):
        pieces.append(text[start:end.end()])
        start = end.end()
    return [piece for piece in [*pieces, text[start:]] if piece]


def check_citations(sentence: str, facts: Facts) -> list[Problem]:
    problems = []
    named = facts.named_in(sentence)
    for review_id in dict.fromkeys(REVIEW_ID.findall(sentence)):
        review = facts.reviews.get(review_id)
        if review is None or review.parent_asin not in facts.products:
            problems.append(Problem(kind="citation", message=f"{review_id} is not a review that search_reviews found."))
        elif named and review.parent_asin not in named:
            problems.append(Problem(kind="citation", message=(
                f"{review_id} is a review of {facts.products[review.parent_asin]!r}, but the sentence that cites it "
                "names another product."
            )))
    return problems


def check_quotes(sentence: str, quotes: list[str], question: str, facts: Facts) -> list[Problem]:
    """A quote belongs to the first citation after it or, if there is none, to the last one before it."""
    problems = []
    for held in HELD_QUOTE.finditer(sentence):
        quote = quotes[int(held[1])]
        known = [plain(question), *(plain(title) for title in facts.products.values())]
        if len(quote.split()) < MIN_QUOTE_WORDS or any(is_in(quote, text) for text in known):
            continue
        after = CITATION.search(sentence, held.end())
        before = list(CITATION.finditer(sentence, 0, held.start()))
        citation = after or (before[-1] if before else None)
        cited = REVIEW_ID.findall(citation[0]) if citation else []
        if not cited:
            problems.append(Problem(kind="quote", message=f'The quote "{quote}" has no citation in its sentence.'))
        elif not any(is_in(quote, facts.reviews[review_id].text) for review_id in cited if review_id in facts.reviews):
            problems.append(Problem(kind="quote", message=f'The quote "{quote}" is not in {", ".join(cited)}.'))
    return problems


def check_numbers(sentence: str, facts: Facts) -> tuple[list[Problem], bool]:
    """Also tells whether the sentence contains a number that the counts confirm."""
    named = facts.named_in(sentence)
    stats = [row for row in facts.stats if not named or row["parent_asin"] in named]
    pairs = set()
    for row in stats:
        kinds = ("negative", "mixed", "positive", "neutral", "mentioned")
        pairs |= {(row[kind], row[total]) for kind in kinds for total in ("labeled_reviews", "mentioned")}
        pairs.add((row["labeled_reviews"], row["total_reviews"]))
    counts = {count for pair in pairs for count in pair}
    counts.add(sum({row["parent_asin"]: row["labeled_reviews"] for row in facts.stats}.values()))  # all products
    cited = " ".join(facts.reviews[i].text for i in REVIEW_ID.findall(sentence) if i in facts.reviews)

    problems, confirmed = [], False
    spoken = facts.without_names(HELD_QUOTE.sub("", CITATION.sub("", sentence)))

    def note(shown: str, is_right: bool) -> None:
        nonlocal confirmed
        if is_right:
            confirmed = True
        elif plain(shown) not in cited:  # a number may also come from the review that the sentence cites
            problems.append(Problem(kind="number", message=f"{shown.strip()!r} does not follow from get_aspect_stats."))

    shown_pairs = set()
    for match in COUNT_OF.finditer(spoken):
        pair = (number(match[1]), number(match[2]))
        shown_pairs.add(pair)
        note(match[0], pair in pairs)
    # A percentage next to counts has to be the result of those counts.
    allowed = [(count, total) for count, total in (shown_pairs & pairs or pairs) if total]
    for match in PERCENT.finditer(spoken):
        tolerance = 0.5 * 10 ** -len(match[1].partition(".")[2]) + 1e-6
        note(match[0], any(abs(100 * count / total - float(match[1])) <= tolerance for count, total in allowed))
    for match in REVIEW_COUNT.finditer(COUNT_OF.sub("", spoken)):
        note(match[0], number(match[1]) in counts)
    return problems, confirmed


def missing_stats(question: str, products: dict[str, str], evidence: list[ToolRecord]) -> list[Problem]:
    """A question about rates needs counts, not a few search results. A call that failed is not asked for again."""
    if not RATE_QUESTION.search(question):
        return []
    tried = {(record.arguments.get("parent_asin"), record.arguments.get("aspect"))
             for record in evidence if record.tool == "get_aspect_stats"}
    problems = []
    for aspect, pattern in ASPECT_WORDS.items():
        missing = [product for product in products if (product, aspect) not in tried]
        compares = len(products) > 1 and COMPARISON.search(question)
        if pattern.search(question) and missing and (compares or len(missing) == len(products)):
            problems.append(Problem(kind="missing_stats", message=(
                f"The question needs get_aspect_stats with aspect {aspect} for {', '.join(missing)}."
            )))
    return problems


def check_answer(question: str, answer: str, products: dict[str, str], evidence: list[ToolRecord]) -> Checked:
    facts = Facts(products, evidence)
    # Quotes are held back first: they may contain full stops, numbers and names of other products.
    quotes: list[str] = []

    def hold(match: re.Match) -> str:
        quotes.append(match[1] or match[2])
        return f"\x00{len(quotes) - 1}\x00"

    problems, kept, confirmed = missing_stats(question, products, evidence), [], False
    for sentence in split_sentences(QUOTE.sub(hold, answer)):
        number_problems, has_number = check_numbers(sentence, facts)
        found = check_citations(sentence, facts) + check_quotes(sentence, quotes, question, facts) + number_problems
        problems += found
        if not found:
            kept.append(sentence)
            confirmed = confirmed or has_number

    verified = HELD_QUOTE.sub(lambda match: f'"{quotes[int(match[1])]}"', "".join(kept)).strip()
    cited = list(dict.fromkeys(REVIEW_ID.findall(verified)))
    supported = bool(cited) or confirmed
    if not supported and not problems:
        problems.append(Problem(kind="unsupported", message="The answer cites no review and gives no counts."))
    return Checked(problems=problems, verified=verified, cited_review_ids=cited, supported=supported)


def separate_citations(answer: str) -> str:
    """Write [r_1, r_2] as [r_1] [r_2], the form the web page turns into links."""
    return CITATION.sub(lambda match: " ".join(f"[{review_id}]" for review_id in REVIEW_ID.findall(match[0])), answer)


def stats_summary(products: dict[str, str], evidence: list[ToolRecord]) -> str:
    """The counts in plain sentences, for when there is no usable answer from the model."""
    lines = []
    for row in Facts(products, evidence).stats:
        if row["labeled_reviews"]:
            name = " ".join(products[row["parent_asin"]].split()[:3])
            rate = 100 * row["negative"] / row["labeled_reviews"]
            lines.append(f"{name}: {row['negative']} of {row['labeled_reviews']} labeled reviews complain about "
                         f"{row['aspect'].replace('_', ' ')} ({rate:.1f}%).")
    return "\n".join(dict.fromkeys(lines))
