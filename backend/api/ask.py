"""POST /ask: plain RAG, one search and one model call, without the agent (the baseline of step 07)."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Request
from google.genai import errors
from pydantic import BaseModel, StringConstraints

from backend.api import limits
from backend.api.reviews import ConnectionDep, SettingsDep
from backend.llm import MissingApiKeyError
from backend.plain_rag import Answer, answer_question

router = APIRouter()


class Question(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]
    parent_asin: str


@router.post("/ask")
def ask(body: Question, conn: ConnectionDep, settings: SettingsDep, request: Request) -> Answer:
    question_id = limits.admit_request(settings, request)
    try:
        answer = answer_question(conn, settings, body.question, body.parent_asin)
    except MissingApiKeyError as error:
        limits.note_model_calls(settings, question_id, 0)
        raise HTTPException(status_code=503, detail="The language model is unavailable. Try again later.") from error
    except errors.APIError as error:
        limits.note_model_calls(settings, question_id, 1)
        raise HTTPException(status_code=503, detail="The language model is unavailable. Try again later.") from error
    limits.note_model_calls(settings, question_id, 1)  # at most one; counted as one
    return answer