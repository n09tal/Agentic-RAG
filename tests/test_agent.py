"""The agent with a scripted Gemini: each test sets what the model asks for and checks what the agent does."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from google.genai import errors, types

from backend.agent.graph import QUOTA_USED_UP, TIMED_OUT, run_agent
from backend.agent.nodes import MAX_REVISIONS, MAX_TOOL_CALLS, NOT_ENOUGH_MESSAGE, PARTIAL_NOTE, UNAVAILABLE_MESSAGE
from backend.agent.prompts import NOT_ENOUGH
from backend.config import Settings
from backend.llm import MissingApiKeyError
from backend.mcp.executor import LocalExecutor
from backend.tools.amazon.toolbox import ToolError, ToolUnavailableError, list_tools
from evals.agent_examples import run_entry
from tests.conftest import REVIEW_BODY, VECTOR

SETTINGS = Settings(_env_file=None, database_url="postgresql://unused", snapshot_id="demo-test",
                    label_version="aspects-test", embedding_model="test-model")
SONY = {"P1": "Sony WH-1000XM5"}
SEARCH = ("search_reviews", {"parent_asin": "P1", "query": "tight fit"})
STATS = ("get_aspect_stats", {"parent_asin": "P1", "aspect": "comfort"})
FOUND = {"excerpts": [{"review_id": "r_1", "parent_asin": "P1", "title": "Tight", "chunk_text": REVIEW_BODY}]}
COUNTS = {"parent_asin": "P1", "aspect": "comfort", "negative": 2, "mixed": 0, "positive": 1, "neutral": 0,
          "mentioned": 3, "labeled_reviews": 8, "total_reviews": 8, "complaint_rate": 0.25, "status": "ok"}


def asks_for(*calls):
    return types.Content(role="model", parts=[
        types.Part(function_call=types.FunctionCall(id=f"call_{number}", name=name, args=arguments))
        for number, (name, arguments) in enumerate(calls)
    ])


def says(text):
    return types.Content(role="model", parts=[types.Part(text="Let me think.", thought=True), types.Part(text=text)])


class FakeTools:
    """Returns the prepared result of each tool and remembers the calls."""

    def __init__(self, **results):
        self.results = results
        self.calls = []

    async def list_tools(self):
        return list_tools()

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        result = self.results.get(name, {"ok": True})
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def gemini(monkeypatch):
    """Put the model's messages into `script`; `requests` keeps what the agent sent each time."""
    gemini = SimpleNamespace(script=[], requests=[])

    async def fake_generate(settings, system, messages, tools, may_call_tools):
        gemini.requests.append({"messages": list(messages), "tools": tools, "may_call_tools": may_call_tools})
        step = gemini.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return await step if asyncio.iscoroutine(step) else step

    monkeypatch.setattr("backend.agent.nodes.generate_with_tools", fake_generate)
    return gemini


def run(tools, question="Do reviewers mention a tight fit?", products=SONY, settings=SETTINGS):
    return asyncio.run(run_agent(settings, tools, question, products))


def tool_replies(message):
    return [part.function_response for part in message.parts]


def test_the_agent_runs_the_tools_the_model_chose_and_returns_its_answer(gemini):
    gemini.script = [asks_for(SEARCH, STATS), says("Some do [r_1].")]
    tools = FakeTools(search_reviews=FOUND, get_aspect_stats=COUNTS)

    state = run(tools)

    assert tools.calls == [SEARCH, STATS]
    assert (state["status"], state["answer"], state["model_calls"]) == ("answered", "Some do [r_1].", 2)
    assert [(record.tool, record.outcome) for record in state["evidence"]] == [
        ("search_reviews", "ok"), ("get_aspect_stats", "ok"),
    ]
    first, second = gemini.requests
    assert "P1: Sony WH-1000XM5" in first["messages"][0].parts[0].text
    assert [tool.name for tool in first["tools"]] == ["find_products", "get_aspect_stats", "search_reviews"]
    replies = tool_replies(second["messages"][-1])
    assert [(reply.id, reply.response) for reply in replies] == [
        ("call_0", FOUND), ("call_1", COUNTS),
    ]


def test_real_tools_give_the_model_real_evidence(gemini, one_review_database_url, monkeypatch):
    monkeypatch.setattr("backend.tools.amazon.toolbox.embed_question", lambda settings, query: VECTOR)
    gemini.script = [asks_for(("find_products", {"query": "WH-1000XM5"})), asks_for(SEARCH, STATS), says("Yes [r_1].")]
    settings = SETTINGS.model_copy(update={"database_url": one_review_database_url})

    state = asyncio.run(run_agent(settings, LocalExecutor(settings), "Is the WH-1000XM5 tight?", {}))

    found, searched, counted = state["evidence"]
    assert (state["status"], state["cited_review_ids"]) == ("answered", ["r_1"])
    assert state["products"] == SONY
    assert searched.result["excerpts"][0]["chunk_text"] == REVIEW_BODY
    assert (counted.result["negative"], counted.result["labeled_reviews"]) == (1, 1)


def test_an_ambiguous_name_ends_the_run_and_asks_the_user(gemini):
    candidate = {"parent_asin": "P1", "title": "Sony WH-1000XM5"}
    gemini.script = [asks_for(("find_products", {"query": "Sony XM5"}))]
    tools = FakeTools(find_products={"status": "needs_choice", "products": [candidate]})

    state = run(tools, "Is the Sony XM5 tight?", {})

    assert (state["status"], state["candidates"]) == ("needs_choice", [candidate])
    assert state["products"] == {}
    assert len(gemini.requests) == 1


def test_a_product_the_user_did_not_confirm_is_never_queried(gemini):
    gemini.script = [asks_for(("search_reviews", {"parent_asin": "P2", "query": "tight"})), says(NOT_ENOUGH)]
    tools = FakeTools()

    state = run(tools)

    assert tools.calls == []
    assert state["evidence"][0].outcome == "error"
    assert "find_products" in tool_replies(gemini.requests[1]["messages"][-1])[0].response["error"]


def test_a_tool_error_goes_back_to_the_model(gemini):
    gemini.script = [asks_for(STATS), says(NOT_ENOUGH)]

    state = run(FakeTools(get_aspect_stats=ToolError("aspect: must be one of ...")))

    assert tool_replies(gemini.requests[1]["messages"][-1])[0].response == {"error": "aspect: must be one of ..."}
    assert (state["status"], state["answer"]) == ("not_enough_evidence", NOT_ENOUGH_MESSAGE)


def test_the_agent_stops_calling_tools_when_the_budget_is_used_up(gemini):
    gemini.script = [asks_for(*[SEARCH] * 4), asks_for(*[SEARCH] * 4), says("Done [r_1].")]
    tools = FakeTools(search_reviews=FOUND)

    state = run(tools)

    assert len(tools.calls) == len(state["evidence"]) == MAX_TOOL_CALLS
    assert [request["may_call_tools"] for request in gemini.requests] == [True, True, False]
    replies = tool_replies(gemini.requests[2]["messages"][-1])
    assert len(replies) == 4
    assert "no tool calls left" in replies[-1].response["error"]


def test_the_longest_possible_run_fits_the_step_limit(gemini):
    drafts = [says("Made up [r_ff].")] * MAX_REVISIONS + [says("Done [r_1].")]
    gemini.script = [asks_for(SEARCH) for _ in range(MAX_TOOL_CALLS)] + drafts

    assert run(FakeTools(search_reviews=FOUND))["answer"] == "Done [r_1]."


def test_an_empty_reply_is_not_shown_as_an_answer(gemini):
    gemini.script = [types.Content(role="model", parts=[])]

    assert run(FakeTools())["status"] == "not_enough_evidence"


def test_a_wrong_citation_is_sent_back_and_corrected(gemini):
    gemini.script = [asks_for(SEARCH), says("They hurt [r_ff]."), says("They squeeze [r_1].")]

    state = run(FakeTools(search_reviews=FOUND))

    assert (state["status"], state["answer"]) == ("answered", "They squeeze [r_1].")
    assert (state["problems"], state["revisions"], state["cited_review_ids"]) == (["citation"], 1, ["r_1"])
    assert "r_ff is not a review that search_reviews found" in gemini.requests[2]["messages"][-1].parts[0].text


def test_missing_counts_are_fetched_after_the_check(gemini):
    gemini.script = [asks_for(SEARCH), says("Many do [r_1]."), asks_for(STATS), says("2 of 8 reviews (25%) do.")]

    state = run(FakeTools(search_reviews=FOUND, get_aspect_stats=COUNTS), "How many complain about comfort?")

    assert (state["status"], state["problems"]) == ("answered", ["missing_stats"])
    assert [record.tool for record in state["evidence"]] == ["search_reviews", "get_aspect_stats"]


def test_after_two_corrections_only_the_verified_part_is_shown(gemini):
    gemini.script = [asks_for(SEARCH)] + [says("They squeeze [r_1]. About 60% agree.")] * (MAX_REVISIONS + 1)

    state = run(FakeTools(search_reviews=FOUND))

    assert (state["status"], state["revisions"]) == ("partial", MAX_REVISIONS)
    assert state["answer"] == f"They squeeze [r_1].\n\n{PARTIAL_NOTE}"
    assert gemini.script == []


def test_nothing_is_shown_when_no_part_is_verified(gemini):
    gemini.script = [asks_for(SEARCH)] + [says("Everyone loves them.")] * (MAX_REVISIONS + 1)

    state = run(FakeTools(search_reviews=FOUND))

    assert (state["status"], state["answer"]) == ("not_enough_evidence", NOT_ENOUGH_MESSAGE)


def test_an_unknown_product_asks_the_user_to_rephrase(gemini):
    gemini.script = [asks_for(("find_products", {"query": "Bose QC45"}))]

    state = run(FakeTools(find_products={"status": "not_found", "products": []}), "Is the Bose QC45 tight?", {})

    assert state["status"] == "not_found"
    assert '"Bose QC45"' in state["answer"] and "Try another name" in state["answer"]
    assert len(gemini.requests) == 1


def test_a_slow_model_ends_the_run_but_keeps_the_counts(gemini):
    gemini.script = [asks_for(STATS), asyncio.sleep(60)]
    settings = SETTINGS.model_copy(update={"agent_timeout_seconds": 0.5})

    state = run(FakeTools(get_aspect_stats=COUNTS), settings=settings)

    assert state["status"] == "timed_out"
    assert state["answer"] == (
        f"Sony WH-1000XM5: 2 of 8 labeled reviews complain about comfort (25.0%).\n\n{TIMED_OUT}"
    )


def test_a_used_up_quota_ends_the_run_with_a_clear_message(gemini):
    gemini.script = [errors.ClientError(429, {"error": {"message": "quota"}})]

    state = run(FakeTools())

    assert (state["status"], state["answer"]) == ("failed", QUOTA_USED_UP)


def test_unavailable_tools_count_as_calls_and_end_in_a_clear_message(gemini):
    gemini.script = [asks_for(SEARCH), asks_for(SEARCH), says(NOT_ENOUGH)]

    state = run(FakeTools(search_reviews=ToolUnavailableError("down")))

    assert [record.outcome for record in state["evidence"]] == ["unavailable", "unavailable"]
    assert (state["status"], state["answer"]) == ("failed", UNAVAILABLE_MESSAGE)


def test_a_missing_key_is_reported_as_a_setup_mistake(gemini):
    gemini.script = [MissingApiKeyError("GEMINI_API_KEY is not set.")]

    with pytest.raises(MissingApiKeyError):
        run(FakeTools())


def test_a_saved_run_shows_the_tool_choice_but_no_review_text(gemini):
    gemini.script = [asks_for(SEARCH), says(f'"{REVIEW_BODY}" [r_1]')]
    state = run(FakeTools(search_reviews=FOUND))

    entry = run_entry(SETTINGS, ["P1"], {("search_reviews", "P1")}, state)
    missing_stats = run_entry(SETTINGS, ["P1"], {("search_reviews", "P1"), ("get_aspect_stats", "P1")}, state)

    assert entry["chose_the_needed_tools"] is True
    assert missing_stats["chose_the_needed_tools"] is False
    assert entry["tool_calls"][0]["result"] == {"review_ids": ["r_1"]}
    assert REVIEW_BODY not in json.dumps(entry)
