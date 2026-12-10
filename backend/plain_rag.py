"""Plain RAG, the baseline before the agent: search one product's reviews, then let Gemini answer from them only."""

import html
import re

import psycopg
from pydantic import BaseModel

from backend.config import Settings
from backend.llm import generate_text
from backend.tools.amazon.search_reviews import ReviewHit, embed_question, search_reviews
from ingest.chunk_reviews import PARAGRAPH_BREAK

TOP_K = 5
NOT_ENOUGH = "NOT_ENOUGH_EVIDENCE"
NOT_ENOUGH_MESSAGE = "The reviews I found do not answer this question."
CITATION = re.compile(r"\s*\[(r_[0-9a-f]+)\]")

PROMPT = """You answer questions about one pair of headphones using only the Amazon review excerpts below.

Rules:
- Use only the excerpts. If they do not answer the question, reply with exactly {not_enough}.
- After each claim, cite the excerpts it comes from, each id in its own brackets, e.g. [r_0a1b] [r_2c3d].
- Do not invent numbers or percentages. Answer in at most 5 short sentences.

Question: {question}

Excerpts:
{excerpts}"""


class RunInfo(BaseModel):
    """What produced an answer: which models, how many excerpts and which data snapshot."""

    model: str
    embedding_model: str
    top_k: int
    snapshot_id: str


class Answer(BaseModel):
    answer: str
    cited_review_ids: list[str]
    sources: list[ReviewHit]
    run: RunInfo


def build_prompt(question: str, hits: list[ReviewHit]) -> str:
    excerpts = "\n".join(
        f"[{hit.review_id}] ({hit.rating} stars) {html.unescape(PARAGRAPH_BREAK.sub(' ', hit.chunk_text))}"
        for hit in hits
    )
    return PROMPT.format(not_enough=NOT_ENOUGH, question=question, excerpts=excerpts)


def answer_question(conn: psycopg.Connection, settings: Settings, question: str, parent_asin: str) -> Answer:
    run = RunInfo(model=settings.gemini_model, embedding_model=settings.embedding_model, top_k=TOP_K,
                  snapshot_id=settings.snapshot_id)
    hits = search_reviews(conn, settings, embed_question(settings, question), parent_asin, TOP_K)
    not_enough = Answer(answer=NOT_ENOUGH_MESSAGE, cited_review_ids=[], sources=hits, run=run)
    if not hits:
        return not_enough

    reply = generate_text(settings, build_prompt(question, hits)).strip()
    # Drop citations of reviews that were not retrieved: the model must not point to anything else.
    retrieved = {hit.review_id for hit in hits}
    reply = CITATION.sub(lambda match: match[0] if match[1] in retrieved else "", reply)
    cited = list(dict.fromkeys(CITATION.findall(reply)))

    if NOT_ENOUGH in reply or not cited:
        return not_enough
    return Answer(answer=reply, cited_review_ids=cited, sources=hits, run=run)