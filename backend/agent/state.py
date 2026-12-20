"""What the agent remembers while it works on one question."""

import operator
from typing import Annotated, Any, Literal, TypedDict

from google.genai import types
from pydantic import BaseModel


class ToolRecord(BaseModel):
    """One tool call: what the model asked for and what came back."""

    tool: str
    arguments: dict[str, Any]
    outcome: Literal["ok", "error"]
    result: dict[str, Any]
    ms: int


class AgentState(TypedDict):
    question: str
    products: dict[str, str]  # confirmed products: parent_asin -> title
    messages: Annotated[list[types.Content], operator.add]  # the conversation with Gemini
    evidence: Annotated[list[ToolRecord], operator.add]
    model_calls: Annotated[int, operator.add]
    candidates: list[dict[str, Any]]  # products the user has to choose from
    status: Literal["running", "answered", "needs_choice"]
    answer: str
