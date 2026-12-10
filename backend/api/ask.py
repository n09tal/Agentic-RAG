"""POST /ask: the question box of the web page."""

from typing import Annotated

from fastapi import APIRouter, HTTPException
from google.genai import errors
from pydantic import BaseModel, StringConstraints

from backend.api.reviews import ConnectionDep, SettingsDep
from backend.llm import MissingApiKeyError
from backend.plain_rag import Answer, answer_question

router = APIRouter()


class Question(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]
    parent_asin: str


@router.post("/ask")
def ask(body: Question, conn: ConnectionDep, settings: SettingsDep) -> Answer:
    try:
        return answer_question(conn, settings, body.question, body.parent_asin)
    except (errors.APIError, MissingApiKeyError) as error:
        raise HTTPException(status_code=503, detail="The language model is unavailable. Try again later.") from error