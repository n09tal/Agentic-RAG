"""Limits of the public page: how often one visitor may ask, and how many model calls all visitors share a day.

Every question that would call Gemini is counted in PostgreSQL before it runs, so all backend processes
count the same questions. A refused question gets HTTP 429 with a message for the page.
"""

import hashlib
import logging

import psycopg
from fastapi import HTTPException, Request

from backend.config import Settings

logger = logging.getLogger(__name__)

TOO_FAST = "Too many questions in a short time. Please wait a minute and try again."
VISITOR_DAY = "You have reached today's question limit for this demo. Please try again tomorrow."
BUDGET = "The demo has used today's model budget. Please try again tomorrow."
UNAVAILABLE = "The service is unavailable right now. Please try again later."

# A question still running, or one whose run stopped before reporting its model calls, counts as a typical one.
UNREPORTED_MODEL_CALLS = 4

# The free Gemini quota starts again at midnight Pacific time, so the demo's day does too.
TODAY = "(date_trunc('day', now() AT TIME ZONE 'America/Los_Angeles') AT TIME ZONE 'America/Los_Angeles')"

COUNTS = f"""
SELECT count(*) FILTER (WHERE client_hash = %(client)s AND asked_at > now() - interval '1 minute'),
       count(*) FILTER (WHERE client_hash = %(client)s AND asked_at >= {TODAY}),
       coalesce(sum(coalesce(model_calls, %(unreported)s)) FILTER (WHERE asked_at >= {TODAY}), 0)
FROM question_log
WHERE asked_at >= least({TODAY}, now() - interval '1 minute')
"""

DELETE_OLD = """
DELETE FROM question_log
WHERE id IN (SELECT id FROM question_log WHERE asked_at < now() - interval '2 days' LIMIT 100)
"""


class LimitError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def client_address(request: Request) -> str:
    """The visitor's address. Behind the HTTPS proxy, uvicorn takes it from X-Forwarded-For."""
    return request.client.host if request.client else "unknown"


def admit(conn: psycopg.Connection, settings: Settings, address: str) -> int:
    """Count this visitor's question, or raise LimitError. Returns the id of its row."""
    client = hashlib.sha256(address.encode("utf-8")).hexdigest()
    with conn.transaction():
        # Two questions of one visitor at the same moment are counted one after the other.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (client,))
        conn.execute(DELETE_OLD)
        last_minute, today, model_calls = conn.execute(
            COUNTS, {"client": client, "unreported": UNREPORTED_MODEL_CALLS}
        ).fetchone()
        if last_minute >= settings.questions_per_minute:
            raise LimitError(TOO_FAST)
        if today >= settings.questions_per_day:
            raise LimitError(VISITOR_DAY)
        if model_calls >= settings.model_calls_per_day:
            raise LimitError(BUDGET)
        row = conn.execute("INSERT INTO question_log (client_hash) VALUES (%s) RETURNING id", (client,)).fetchone()
        return row[0]


def refused(error: LimitError) -> HTTPException:
    return HTTPException(status_code=429, detail=error.message)


def admit_request(settings: Settings, request: Request) -> int:
    """admit() on a connection of its own, for endpoints that do not open the session account anyway."""
    try:
        with psycopg.connect(settings.session_url, autocommit=True, connect_timeout=5) as conn:
            return admit(conn, settings, client_address(request))
    except LimitError as error:
        raise refused(error) from error
    except psycopg.OperationalError as error:
        logger.exception("could not count a question")
        raise HTTPException(status_code=503, detail=UNAVAILABLE) from error


def note_model_calls(settings: Settings, question_id: int, model_calls: int) -> None:
    """Replace the estimate of a finished question with the model calls it made. A failure only loses the count."""
    try:
        with psycopg.connect(settings.session_url, autocommit=True, connect_timeout=5) as conn:
            conn.execute("UPDATE question_log SET model_calls = %s WHERE id = %s", (model_calls, question_id))
    except psycopg.Error:
        logger.exception("could not note the model calls of question %s", question_id)
