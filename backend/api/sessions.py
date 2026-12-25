"""Anonymous conversations and the product choices waiting for a click, both kept in PostgreSQL.

Nothing is kept in memory, so any backend process can continue a conversation or accept a click,
also after a restart. The page holds a random token; the database stores only its hash.
"""

import hashlib
import logging
import secrets
from dataclasses import dataclass

import psycopg
from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from backend.api.reviews import SettingsDep

logger = logging.getLogger(__name__)
router = APIRouter()

CHOICE_MINUTES = 10
NOT_VALID = "This choice is not valid. Please ask your question again."
ALREADY_HANDLED = "This choice was already handled."
EXPIRED = "This selection has expired. Please search again."
UNAVAILABLE = "The assistant is unavailable right now. Please try again later."

CLAIM = """
UPDATE pending_clarifications AS p
SET consumed_at = now(), chosen_asin = %(asin)s
FROM products
WHERE p.request_id = %(request_id)s
  AND p.session_hash = %(session)s
  AND %(asin)s = ANY (p.candidate_ids)
  AND p.expires_at > now()
  AND p.consumed_at IS NULL
  AND products.parent_asin = %(asin)s
RETURNING p.question, products.title
"""

WHY_NOT_CLAIMED = """
SELECT session_hash = %(session)s AND %(asin)s = ANY (candidate_ids), consumed_at IS NOT NULL, expires_at <= now()
FROM pending_clarifications
WHERE request_id = %(request_id)s
"""

# Old rows are removed a few at a time whenever new candidates are saved.
DELETE_OLD = """
DELETE FROM pending_clarifications
WHERE request_id IN (
    SELECT request_id FROM pending_clarifications WHERE expires_at < now() - interval '1 day' LIMIT 100
)
"""


# Conversations are kept for a week; older ones are removed a few at a time when a new one starts.
DELETE_OLD_SESSIONS = """
DELETE FROM chat_sessions
WHERE session_hash IN (
    SELECT session_hash FROM chat_sessions WHERE created_at < now() - interval '7 days' LIMIT 100
)
"""


class ChoiceError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


@dataclass(frozen=True)
class Conversation:
    session_hash: str
    last_question: str | None
    products: dict[str, str]  # confirmed products of the last answer: parent_asin -> title


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(conn: psycopg.Connection, previous_token: str | None = None) -> str:
    """Start a new conversation. The previous one of the same tab is deleted with its open choices."""
    token = secrets.token_urlsafe(32)
    with conn.transaction():
        conn.execute(DELETE_OLD_SESSIONS)
        if previous_token:
            conn.execute("DELETE FROM chat_sessions WHERE session_hash = %s", (hash_token(previous_token),))
        conn.execute("INSERT INTO chat_sessions (session_hash) VALUES (%s)", (hash_token(token),))
    return token


def find_conversation(conn: psycopg.Connection, token: str) -> Conversation | None:
    row = conn.execute(
        "SELECT session_hash, last_question, products FROM chat_sessions WHERE session_hash = %s",
        (hash_token(token),),
    ).fetchone()
    return Conversation(*row) if row else None


def drop_open_choices(conn: psycopg.Connection, session_hash: str) -> None:
    """A new question makes the buttons of the previous one useless. Handled choices stay for checking."""
    conn.execute("DELETE FROM pending_clarifications WHERE session_hash = %s AND consumed_at IS NULL", (session_hash,))


def save_choice(
    conn: psycopg.Connection, request_id: str, session_hash: str, question: str, candidate_ids: list[str]
) -> None:
    with conn.transaction():
        conn.execute(DELETE_OLD)
        conn.execute(
            "INSERT INTO pending_clarifications (request_id, session_hash, question, candidate_ids, expires_at) "
            "VALUES (%s, %s, %s, %s, now() + make_interval(mins => %s))",
            (request_id, session_hash, question, candidate_ids, CHOICE_MINUTES),
        )


def claim_choice(
    conn: psycopg.Connection, session_hash: str, request_id: str, parent_asin: str
) -> tuple[str, dict[str, str]]:
    """Accept a click once: same conversation, one of the candidates, not expired, not handled before.

    One UPDATE checks all of it, so of two clicks at the same time only one starts a run.
    Returns the original question and the chosen product.
    """
    params = {"session": session_hash, "request_id": request_id, "asin": parent_asin}
    row = conn.execute(CLAIM, params).fetchone()
    if row:
        question, title = row
        return question, {parent_asin: title}
    why = conn.execute(WHY_NOT_CLAIMED, params).fetchone()
    if why is None or not why[0]:
        raise ChoiceError(404, NOT_VALID)  # unknown request, another conversation, or not one of the candidates
    if why[1]:
        raise ChoiceError(409, ALREADY_HANDLED)
    if why[2]:
        raise ChoiceError(410, EXPIRED)
    raise ChoiceError(404, NOT_VALID)  # the product is no longer in the database


def remember(conn: psycopg.Connection, session_hash: str, question: str, products: dict[str, str]) -> None:
    """Keep the question and its products, so that a follow-up such as "What about battery?" has a product."""
    conn.execute(
        "UPDATE chat_sessions SET last_question = %s, products = %s WHERE session_hash = %s",
        (question, Jsonb(products), session_hash),
    )


class SessionRequest(BaseModel):
    previous_token: str | None = None  # the conversation this tab had before, to delete it


class SessionResponse(BaseModel):
    session_token: str


@router.post("/sessions")
def new_session(body: SessionRequest, settings: SettingsDep) -> SessionResponse:
    try:
        with psycopg.connect(settings.session_url, autocommit=True, connect_timeout=5) as conn:
            return SessionResponse(session_token=create_session(conn, body.previous_token))
    except psycopg.OperationalError as error:
        logger.exception("could not start a conversation")
        raise HTTPException(status_code=503, detail=UNAVAILABLE) from error
