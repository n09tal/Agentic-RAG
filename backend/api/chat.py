"""POST /chat: the agent answers one question and streams each step as a server-sent event.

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
from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import APIRouter
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, StringConstraints

from backend.agent.graph import run_agent
from backend.agent.state import AgentState, Progress, Status
from backend.api.reviews import SettingsDep
from backend.config import Settings
from backend.mcp.executor import open_executor

logger = logging.getLogger(__name__)

router = APIRouter()

SERVICE_UNAVAILABLE = "The assistant is unavailable right now. Please try again later."


class ChatRequest(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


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


@router.post("/chat", response_class=EventSourceResponse)
async def chat(body: ChatRequest, settings: SettingsDep) -> AsyncIterator[ServerSentEvent]:
    request_id = uuid.uuid4().hex
    started = time.perf_counter()
    yield ServerSentEvent(event="started", data={"request_id": request_id})

    steps: asyncio.Queue[Progress | None] = asyncio.Queue()

    async def answer() -> AgentState:
        try:
            async with open_executor(settings) as executor:
                return await run_agent(settings, executor, body.question, {}, steps.put_nowait)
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
        yield ServerSentEvent(event="error", data={"request_id": request_id, "message": SERVICE_UNAVAILABLE})
        return
    finally:
        task.cancel()  # the browser went away: stop working on an answer nobody reads

    result = build_result(request_id, settings, state)
    logger.info("chat request_id=%s status=%s model_calls=%d tool_calls=%d ms=%d", request_id, result.status,
                result.model_calls, result.tool_calls, round((time.perf_counter() - started) * 1000))
    yield ServerSentEvent(event="result", data=result)
