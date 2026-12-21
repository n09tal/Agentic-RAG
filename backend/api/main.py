import logging
from typing import Annotated

from fastapi import Depends, FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware

from backend.api.ask import router as ask_router
from backend.api.chat import router as chat_router
from backend.api.reviews import router as reviews_router
from backend.api.sessions import router as sessions_router
from backend.config import Settings, get_settings
from backend.db import database_is_reachable

FRONTEND_ORIGINS = ["http://localhost:3000"]

# Uvicorn shows warnings only. Also show the backend's own info lines: request ids, tool calls, how a run ended.
logging.basicConfig(format="%(levelname)s:     %(name)s: %(message)s")
logging.getLogger("backend").setLevel(logging.INFO)

app = FastAPI(title="Agentic-RAG API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=FRONTEND_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)
app.include_router(reviews_router)
app.include_router(ask_router)
app.include_router(chat_router)
app.include_router(sessions_router)

@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def ready(
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, str]:
    if database_is_reachable(settings.database_url):
        return {"status": "ready", "database": "ok"}
    response.status_code = 503
    return {"status": "not_ready", "database": "unreachable"}