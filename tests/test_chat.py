"""POST /chat with a scripted Gemini and fake tools: which events the page receives, in which order."""

import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient

from backend.agent.nodes import CHECKING
from backend.api.chat import SERVICE_UNAVAILABLE, Run, stream_run
from backend.api.main import app
from backend.config import Settings, get_settings
from backend.tools.amazon.toolbox import ToolUnavailableError
from db.migrate import migrate
from tests.conftest import REVIEW_BODY, FakeTools, asks_for, says

SETTINGS = Settings(_env_file=None, database_url="postgresql://unused")
FIND = ("find_products", {"query": "Sony WH-1000XM5"})
STATS = ("get_aspect_stats", {"parent_asin": "P1", "aspect": "comfort"})
SEARCH = ("search_reviews", {"parent_asin": "P1", "query": "tight fit"})
SONY = {"parent_asin": "P1", "title": "Sony WH-1000XM5"}
MATCHED = {"status": "matched", "products": [SONY]}
COUNTS = {"parent_asin": "P1", "aspect": "comfort", "negative": 2, "mixed": 0, "positive": 1, "neutral": 0,
          "mentioned": 3, "labeled_reviews": 8, "total_reviews": 10, "complaint_rate": 0.25, "status": "ok"}
EXCERPT = {"chunk_id": "r_1:1", "review_id": "r_1", "parent_asin": "P1", "rating": 2, "title": "Tight",
           "char_start": 0, "char_end": len(REVIEW_BODY), "chunk_text": REVIEW_BODY, "similarity": 0.9}
FOUND = {"parent_asin": "P1", "snapshot_id": "demo-v1", "excerpts": [EXCERPT]}


@pytest.fixture
def client(fresh_database_url, monkeypatch):
    """The API with fake tools; put their results into `client.tools.results`.

    Every question is counted in question_log, so the API gets a migrated database.
    """
    migrate(fresh_database_url)
    tools = FakeTools()

    @asynccontextmanager
    async def fake_executor(settings):
        yield tools

    monkeypatch.setattr("backend.api.chat.open_executor", fake_executor)
    settings = SETTINGS.model_copy(update={"database_url": fresh_database_url})
    app.dependency_overrides[get_settings] = lambda: settings
    client = TestClient(app)
    client.tools = tools
    yield client
    app.dependency_overrides.clear()


def stream(client, path, body):
    """Post to a streaming endpoint and return the events as (name, data) pairs."""
    with client.stream("POST", path, json=body) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        text = response.read().decode()
    events = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if not line.startswith(":"))
        events.append((fields["event"], json.loads(fields["data"])))
    return events


def ask(client, question="Is the Sony WH-1000XM5 tight?"):
    return stream(client, "/chat", {"question": question})


def test_steps_arrive_before_the_answer_with_its_counts_and_reviews(client, gemini):
    gemini.script = [asks_for(FIND), asks_for(STATS, SEARCH), says("2 of 8 labeled reviews (25%) say so [r_1].")]
    client.tools.results.update(find_products=MATCHED, get_aspect_stats=COUNTS, search_reviews=FOUND)

    events = ask(client)

    names = [name for name, _ in events]
    assert names[0] == "started" and names[-1] == "result"
    assert set(names[1:-1]) == {"progress"}
    steps = [data for name, data in events if name == "progress"]
    started = [step["message"] for step in steps if not step["done"]]
    assert started == ["Finding products…", "Checking review counts…", "Finding supporting reviews…", CHECKING]
    assert sorted(step["step"] for step in steps if step["done"]) == [1, 2, 3, 4]

    result = events[-1][1]
    assert result["request_id"] == events[0][1]["request_id"]
    assert (result["status"], result["answer"]) == ("answered", "2 of 8 labeled reviews (25%) say so [r_1].")
    assert result["products"] == [SONY]
    assert result["counts"][0] | {"negative": 2, "labeled_reviews": 8} == result["counts"][0]
    assert [citation["chunk_text"] for citation in result["citations"]] == [REVIEW_BODY]
    assert (result["model_calls"], result["tool_calls"]) == (3, 3)


def test_an_ambiguous_name_returns_the_candidates(client, gemini):
    other = {"parent_asin": "P2", "title": "Sony WH-1000XM4"}
    gemini.script = [asks_for(("find_products", {"query": "Sony XM"}))]
    client.tools.results["find_products"] = {"status": "needs_choice", "products": [SONY, other]}

    result = ask(client, "Is the Sony XM tight?")[-1][1]

    assert (result["status"], result["candidates"]) == ("needs_choice", [SONY, other])
    assert result["citations"] == result["counts"] == []


def test_an_agent_that_cannot_start_ends_the_stream_with_an_error(client, monkeypatch):
    @asynccontextmanager
    async def broken_executor(settings):
        raise ToolUnavailableError("The tool server did not start.")
        yield

    monkeypatch.setattr("backend.api.chat.open_executor", broken_executor)

    events = ask(client)

    assert [name for name, _ in events] == ["started", "error"]
    assert events[1][1] == {"request_id": events[0][1]["request_id"], "message": SERVICE_UNAVAILABLE}


def test_a_too_short_question_is_rejected_before_the_agent_runs(client):
    response = client.post("/chat", json={"question": "  a "})

    assert response.status_code == 422
    assert client.tools.calls == []


def test_the_agent_stops_when_the_browser_goes_away(gemini, monkeypatch):
    stopped = asyncio.Event()

    class SlowTools(FakeTools):
        async def call_tool(self, name, arguments):
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                stopped.set()
                raise

    @asynccontextmanager
    async def slow_executor(settings):
        yield SlowTools()

    monkeypatch.setattr("backend.api.chat.open_executor", slow_executor)
    gemini.script = [asks_for(FIND)]

    async def leave_after_the_first_step():
        events = stream_run(Run("Is the Sony WH-1000XM5 tight?", {}, None, None), SETTINGS)
        assert (await anext(events)).event == "started"
        assert (await anext(events)).data.message == "Finding products…"
        await events.aclose()
        await asyncio.wait_for(stopped.wait(), timeout=5)

    asyncio.run(leave_after_the_first_step())
