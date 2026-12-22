"""POST /chat: the agent answers one question and streams each step as a server-sent event.
POST /chat/choice: the user picked one of the candidates; the original question is answered for that product.

With a session token from POST /sessions, a question can follow up on the previous one, and a
"Which product did you mean?" is saved so that one of its candidates can be clicked once.

Events, in this order:
    started   {"request_id"}                     at once, so the page can show that work began
    progress  {"step", "message", "done", "ok"}  when a tool call or a check starts or finishes
    result    ChatResult                         the answer with its evidence, always the last event
    error     {"request_id", "message"}          instead of result, if the agent could not run at all
"""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, StringConstraints

from backend.agent.graph import run_agent
from backend.agent.state import AgentState, Progress, Status
from backend.api import limits, sessions
from backend.api.reviews import SettingsDep
from backend.config import Settings
from backend.mcp.executor import open_executor

logger = logging.getLogger(__name__)

router = APIRouter()

SERVICE_UNAVAILABLE = "The assistant is unavailable right now. Please try again later."
SESSION_EXPIRED = "This conversation has ended. Please start a new one."


ShortText = Annotated[str, StringConstraints(max_length=100)]


class ChatRequest(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]
    session_token: ShortText | None = None  # without one there are no follow-ups and no clickable candidates


class ChoiceRequest(BaseModel):
    session_token: ShortText
    request_id: ShortText  # of the answer that listed the candidates
    parent_asin: ShortText


@dataclass(frozen=True)
class Run:
    """What the agent is asked to do, after the session and the choice were checked."""

    question: str
    products: dict[str, str]
    earlier_question: str | None
    session_hash: str | None
    question_id: int | None = None  # its row in question_log, where the model calls are counted


class ProductRef(BaseModel):
    parent_asin: str
    title: str


class AspectCounts(BaseModel):
    """The counts behind a percentage, so the page can show its numerator and denominator."""

    parent_asin: str
    aspect: str
    negative: int
    mentioned: int
    labeled_reviews: int
    total_reviews: int
    complaint_rate: float | None
    status: Literal["ok", "partial_coverage", "insufficient_data"]


class Excerpt(BaseModel):
    """The part of a cited review that the agent read."""

    review_id: str
    parent_asin: str
    rating: int
    title: str
    chunk_text: str
    char_start: int
    char_end: int


class RunInfo(BaseModel):
    model: str
    snapshot_id: str
    label_version: str


class ChatResult(BaseModel):
    request_id: str
    status: Status
    answer: str  # cites reviews as [r_...]
    products: list[ProductRef]  # the confirmed products the answer is about
    candidates: list[ProductRef]  # for status needs_choice
    counts: list[AspectCounts]
    citations: list[Excerpt]  # the reviews cited in the answer, in order
    model_calls: int
    tool_calls: int
    run: RunInfo


def build_result(request_id: str, settings: Settings, state: AgentState) -> ChatResult:
    ok = [record for record in state["evidence"] if record.outcome == "ok"]
    counts = {
        (record.result["parent_asin"], record.result["aspect"]): AspectCounts.model_validate(record.result)
        for record in ok if record.tool == "get_aspect_stats"
    }
    excerpts: dict[str, dict] = {}
    for record in ok:
        if record.tool == "search_reviews":
            for hit in record.result["excerpts"]:
                excerpts.setdefault(hit["review_id"], hit)
    return ChatResult(
        request_id=request_id,
        status=state["status"],
        answer=state["answer"],
        products=[ProductRef(parent_asin=asin, title=title) for asin, title in state["products"].items()],
        candidates=[ProductRef.model_validate(product) for product in state["candidates"]],
        counts=list(counts.values()),
        # The checks only pass citations of reviews that search_reviews found.
        citations=[Excerpt.model_validate(excerpts[review_id]) for review_id in state["cited_review_ids"]
                   if review_id in excerpts],
        model_calls=state["model_calls"],
        tool_calls=len(state["evidence"]),
        run=RunInfo(
            model=settings.gemini_model, snapshot_id=settings.snapshot_id, label_version=settings.label_version
        ),
    )


def with_database[T](settings: Settings, work: Callable[[psycopg.Connection], T]) -> T:
    try:
        with psycopg.connect(settings.session_url, autocommit=True, connect_timeout=5) as conn:
            return work(conn)
    except psycopg.OperationalError as error:
        logger.exception("chat could not reach the database")
        raise HTTPException(status_code=503, detail=SERVICE_UNAVAILABLE) from error


def start_question(body: ChatRequest, settings: SettingsDep, request: Request) -> Run:
    """Checked before the stream starts, so that a wrong token or a limit gets a plain HTTP error."""

    def begin(conn: psycopg.Connection) -> Run:
        conversation = None
        if body.session_token is not None:
            conversation = sessions.find_conversation(conn, body.session_token)
            if conversation is None:
                raise HTTPException(status_code=401, detail=SESSION_EXPIRED)
        try:
            question_id = limits.admit(conn, settings, limits.client_address(request))
        except limits.LimitError as error:
            raise limits.refused(error) from error
        if conversation is None:
            return Run(body.question, {}, None, None, question_id)
        sessions.drop_open_choices(conn, conversation.session_hash)
        return Run(body.question, conversation.products, conversation.last_question, conversation.session_hash,
                   question_id)

    return with_database(settings, begin)


def start_choice(body: ChoiceRequest, settings: SettingsDep, request: Request) -> Run:
    session_hash = sessions.hash_token(body.session_token)

    def claim(conn: psycopg.Connection) -> Run:
        # One transaction: a refused click is not counted, and a click over the limit stays open.
        try:
            with conn.transaction():
                question_id = limits.admit(conn, settings, limits.client_address(request))
                question, product = sessions.claim_choice(conn, session_hash, body.request_id, body.parent_asin)
        except limits.LimitError as error:
            raise limits.refused(error) from error
        except sessions.ChoiceError as error:
            raise HTTPException(status_code=error.status_code, detail=error.message) from error
        return Run(question, product, None, session_hash, question_id)

    return with_database(settings, claim)


def save_outcome(settings: Settings, run: Run, request_id: str, state: AgentState) -> None:
    """Keep what the next request of this conversation needs: the candidates to click, or the products."""
    with psycopg.connect(settings.session_url, autocommit=True, connect_timeout=5) as conn:
        if state["status"] == "needs_choice":
            ids = [product["parent_asin"] for product in state["candidates"]]
            sessions.save_choice(conn, request_id, run.session_hash, run.question, ids)
        elif state["products"]:
            sessions.remember(conn, run.session_hash, run.question, state["products"])


@router.post("/chat", response_class=EventSourceResponse)
async def chat(run: Annotated[Run, Depends(start_question)], settings: SettingsDep) -> AsyncIterator[ServerSentEvent]:
    async for event in stream_run(run, settings):
        yield event


@router.post("/chat/choice", response_class=EventSourceResponse)
async def choose(run: Annotated[Run, Depends(start_choice)], settings: SettingsDep) -> AsyncIterator[ServerSentEvent]:
    async for event in stream_run(run, settings):
        yield event


async def stream_run(run: Run, settings: Settings) -> AsyncIterator[ServerSentEvent]:
    request_id = uuid.uuid4().hex
    started = time.perf_counter()
    yield ServerSentEvent(event="started", data={"request_id": request_id})

    steps: asyncio.Queue[Progress | None] = asyncio.Queue()

    async def answer() -> AgentState:
        try:
            async with open_executor(settings) as executor:
                return await run_agent(
                    settings, executor, run.question, run.products, steps.put_nowait, run.earlier_question
                )
        finally:
            steps.put_nowait(None)  # no more steps

    task = asyncio.create_task(answer())
    try:
        while (progress := await steps.get()) is not None:
            yield ServerSentEvent(event="progress", data=progress)
        state = await task
    except Exception:
        # A missing API key or a tool server that did not start: there is no answer to show.
        logger.exception("chat request_id=%s could not run the agent", request_id)
        if run.question_id is not None:
            await asyncio.to_thread(limits.note_model_calls, settings, run.question_id, 0)
        yield ServerSentEvent(event="error", data={"request_id": request_id, "message": SERVICE_UNAVAILABLE})
        return
    finally:
        task.cancel()  # the browser went away: stop working on an answer nobody reads

    if run.question_id is not None:
        await asyncio.to_thread(limits.note_model_calls, settings, run.question_id, state["model_calls"])
    if run.session_hash is not None:
        try:
            await asyncio.to_thread(save_outcome, settings, run, request_id, state)
        except Exception:
            logger.exception("chat request_id=%s could not save the conversation", request_id)
            if state["status"] == "needs_choice":  # candidates that cannot be clicked are no use
                yield ServerSentEvent(event="error", data={"request_id": request_id, "message": SERVICE_UNAVAILABLE})
                return

    result = build_result(request_id, settings, state)
    logger.info("chat request_id=%s status=%s model_calls=%d tool_calls=%d ms=%d", request_id, result.status,
                result.model_calls, result.tool_calls, round((time.perf_counter() - started) * 1000))
    yield ServerSentEvent(event="result", data=result)
