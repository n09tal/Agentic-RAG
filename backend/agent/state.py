"""What the agent remembers while it works on one question."""

import operator
from typing import Annotated, Any, Literal, TypedDict

from google.genai import types
from pydantic import BaseModel


class ToolRecord(BaseModel):
    """One tool call: what the model asked for and what came back."""

    tool: str
    arguments: dict[str, Any]
    outcome: Literal["ok", "error", "unavailable"]
    result: dict[str, Any]
    ms: int


Status = Literal[
    "running",
    "answered",  # every check passed
    "partial",  # only the part that passed the checks
    "not_enough_evidence",
    "needs_choice",  # the user has to pick one of the candidates
    "not_found",  # no such product: the user has to rephrase
    "timed_out",
    "failed",  # the model or the tools were unavailable
]


class AgentState(TypedDict):
    question: str
    products: dict[str, str]  # confirmed products: parent_asin -> title
    messages: Annotated[list[types.Content], operator.add]  # the conversation with Gemini
    evidence: Annotated[list[ToolRecord], operator.add]
    model_calls: Annotated[int, operator.add]
    candidates: list[dict[str, Any]]  # products the user has to choose from
    not_found: list[str]  # names that match no product
    problems: Annotated[list[str], operator.add]  # kinds of problems the checks found, over all drafts
    revisions: int  # how often the model had to correct its draft
    cited_review_ids: list[str]
    status: Status
    answer: str
