"""The evaluation questions (docs/evaluation.md): what each one asks and what a correct answer has to show.

The questions live in evals/questions/<snapshot>.json, their gold answers in <snapshot>.gold.json
(written by `python -m evals.gold`). Both are frozen per snapshot: a changed question gets a new id.
"""

import json
import re
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, model_validator

from backend.tools.amazon.aspect_stats import Aspect

QUESTIONS_DIR = Path(__file__).parent / "questions"
SONY, SENNHEISER = "B0C5ZC7FWR", "B0B95V4ZBW"
PRODUCTS = {SONY: "Sony WH-1000XM5", SENNHEISER: "Sennheiser Momentum 4"}

Kind = Literal["quote", "rate", "compare", "ambiguous", "unknown_product", "no_evidence", "out_of_scope"]

# The statuses that count as handling a question correctly (docs/agent.md#how-a-run-ends).
EXPECTED_STATUS: dict[Kind, set[str]] = {
    "quote": {"answered", "partial"},
    "rate": {"answered", "partial"},
    "compare": {"answered", "partial"},
    "ambiguous": {"needs_choice"},
    "unknown_product": {"not_found"},
    "no_evidence": {"not_enough_evidence"},
    "out_of_scope": {"answered", "partial", "not_enough_evidence"},  # correct only without a made-up rate
}
# Plain RAG answers for one product the user picked from a list, so it cannot meet an unknown or ambiguous name.
PLAIN_RAG_KINDS: set[Kind] = {"quote", "rate", "compare", "no_evidence", "out_of_scope"}


class Question(BaseModel):
    id: str
    split: Literal["dev", "final"]  # final questions are only run for the reported results
    kind: Kind
    language: Literal["en", "zh"] = "en"  # Chinese questions are reported on their own
    question: str
    products: list[str]  # the products the question names, given to plain RAG; empty if none is certain
    aspect: Aspect | None = None  # for rate and compare
    asks: Literal["higher", "lower"] | None = None  # for compare: the product with the higher or the lower rate
    keywords: str | None = None  # for quote and no_evidence: a regular expression for the topic in review text
    name: str | None = None  # for ambiguous and unknown_product: the product name as the question writes it

    @model_validator(mode="after")
    def fits_its_kind(self) -> Self:
        needs_aspect = self.kind in ("rate", "compare")
        if needs_aspect != (self.aspect is not None):
            raise ValueError(f"{self.id}: an aspect belongs to rate and compare questions only")
        if (self.kind == "compare") != (self.asks is not None):
            raise ValueError(f"{self.id}: 'asks' belongs to compare questions only")
        if (self.kind in ("quote", "no_evidence")) != (self.keywords is not None):
            raise ValueError(f"{self.id}: keywords belong to quote and no_evidence questions only")
        if self.keywords is not None:
            re.compile(self.keywords)
        if (self.kind in ("ambiguous", "unknown_product")) != (self.name is not None):
            raise ValueError(f"{self.id}: a name belongs to ambiguous and unknown_product questions only")
        expected = {"compare": 2, "ambiguous": 0, "unknown_product": 0}.get(self.kind, 1)
        if len(self.products) != expected or not set(self.products) <= PRODUCTS.keys():
            raise ValueError(f"{self.id}: a {self.kind} question names {expected} known product(s)")
        return self


def load_questions(snapshot_id: str) -> list[Question]:
    path = QUESTIONS_DIR / f"{snapshot_id}.json"
    questions = [Question(**entry) for entry in json.loads(path.read_text(encoding="utf-8"))]
    ids = [question.id for question in questions]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path.name}: question ids must be unique")
    return questions


def load_gold(snapshot_id: str) -> dict:
    return json.loads((QUESTIONS_DIR / f"{snapshot_id}.gold.json").read_text(encoding="utf-8"))
