"""The tools through MCP. Most tests start the real server process, as the backend does."""

import asyncio
import logging
import sys
import time

import pytest
from mcp import StdioServerParameters
from psycopg.conninfo import make_conninfo

from backend.config import Settings
from backend.mcp.client import PROJECT_ROOT, MCPExecutor
from backend.mcp.executor import LocalExecutor, open_executor
from backend.mcp.server import build_server
from backend.tools.amazon.toolbox import ToolError, ToolUnavailableError, list_tools
from tests.conftest import REVIEW_BODY, VECTOR

STATS = ("get_aspect_stats", {"parent_asin": "P1", "aspect": "comfort"})


def make_settings(database_url="postgresql://unused", **changes):
    return Settings(_env_file=None, **{"database_url": database_url, "gemini_api_key": None, "snapshot_id": "demo-test",
                                       "label_version": "aspects-test", "embedding_model": "test-model", **changes})


def broken_server(instead_of_running_a_tool):
    code = ("import os, time, backend.mcp.server as server; "
            f"server.run_tool = lambda *args: {instead_of_running_a_tool}; server.main()")
    env = {"DATABASE_URL": "postgresql://unused"}
    return StdioServerParameters(command=sys.executable, args=["-c", code], env=env, cwd=PROJECT_ROOT)


def test_mcp_and_local_give_the_same_tools_results_and_errors(one_review_database_url, caplog):
    caplog.set_level(logging.INFO, logger="backend.mcp.executor")

    async def use_tools(mode):
        async with open_executor(make_settings(one_review_database_url, tool_transport=mode)) as tools:
            assert tools.mode == mode
            listed = await tools.list_tools()
            found = await tools.call_tool("find_products", {"query": "索尼 WH-1000XM5"})
            stats = await tools.call_tool(*STATS)
            errors = []
            for name, arguments in [("get_aspect_stats", {"parent_asin": "B000000000", "aspect": "comfort"}),
                                    ("get_aspect_stats", {"parent_asin": "P1", "aspect": "price"}),
                                    ("drop_tables", {})]:
                with pytest.raises(ToolError) as raised:
                    await tools.call_tool(name, arguments)
                errors.append(str(raised.value))
            return listed, found, stats, errors

    local = asyncio.run(use_tools("local"))
    through_mcp = asyncio.run(use_tools("mcp"))

    assert through_mcp == local
    listed, found, stats, errors = through_mcp
    assert [tool.name for tool in listed] == ["find_products", "get_aspect_stats", "search_reviews"]
    assert listed == list_tools()
    assert (found["status"], found["products"][0]["parent_asin"]) == ("matched", "P1")
    assert (stats["negative"], stats["labeled_reviews"]) == (1, 1)
    assert "Call find_products first" in errors[0]
    assert "tool=get_aspect_stats mode=local outcome=ok" in caplog.text
    assert "tool=get_aspect_stats mode=mcp outcome=ok" in caplog.text
    assert "mode=mcp outcome=ToolError" in caplog.text


def test_search_reviews_through_mcp(one_review_database_url, monkeypatch):
    """Runs the server in this process, so that the question can be embedded without calling Gemini."""
    monkeypatch.setattr("backend.tools.amazon.toolbox.embed_question", lambda settings, query: VECTOR)
    settings = make_settings(one_review_database_url)

    async def search():
        async with MCPExecutor(settings, build_server(settings)) as tools:
            return await tools.call_tool("search_reviews", {"parent_asin": "P1", "query": "too tight?"})

    result = asyncio.run(search())

    assert [(hit["review_id"], hit["chunk_text"]) for hit in result["excerpts"]] == [("r_1", REVIEW_BODY)]


def test_a_database_failure_in_the_server_is_reported_without_details(fresh_database_url):
    settings = make_settings(make_conninfo(fresh_database_url, dbname="no_such_database"))

    async def call():
        async with MCPExecutor(settings) as tools:
            with pytest.raises(ToolUnavailableError) as raised:
                await tools.call_tool(*STATS)
            return str(raised.value)

    message = asyncio.run(call())

    assert message.endswith("get_aspect_stats could not run (OperationalError).")


@pytest.mark.parametrize("behavior, timeout", [("os._exit(1)", 20), ("time.sleep(60)", 3)])
def test_a_lost_or_silent_server_ends_the_request(behavior, timeout):
    async def call():
        async with MCPExecutor(make_settings(tool_timeout_seconds=timeout), broken_server(behavior)) as tools:
            started = time.perf_counter()
            with pytest.raises(ToolUnavailableError, match="did not answer get_aspect_stats"):
                await tools.call_tool(*STATS)
            return time.perf_counter() - started

    assert asyncio.run(call()) < 10


def test_a_server_that_does_not_start_is_an_error_and_never_runs_locally(monkeypatch):
    async def call():
        async with open_executor(make_settings()):
            pytest.fail("must not open")

    broken = StdioServerParameters(command=sys.executable, args=["-c", "raise SystemExit(1)"])
    monkeypatch.setattr("backend.mcp.client.server_process", lambda settings: broken)
    monkeypatch.setattr(LocalExecutor, "call_tool", lambda *args: pytest.fail("fell back to local"))
    with pytest.raises(ToolUnavailableError, match="did not start"):
        asyncio.run(call())


def test_an_error_inside_the_block_reaches_the_caller_unchanged():
    async def fail():
        settings = make_settings()
        async with MCPExecutor(settings, build_server(settings)):
            raise KeyError("from the caller")

    with pytest.raises(KeyError, match="from the caller"):
        asyncio.run(fail())
