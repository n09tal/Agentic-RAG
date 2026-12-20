"""The one way the agent runs tools: the same calls, executed in-process ('local') or through MCP ('mcp').

TOOL_TRANSPORT picks the mode. If MCP fails the caller gets an error; it never falls back to local,
because that would hide a broken MCP connection.
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from backend.config import Settings
from backend.mcp.client import MCPExecutor
from backend.tools.amazon.toolbox import ToolInfo, list_tools, run_tool

logger = logging.getLogger(__name__)


class LocalExecutor:
    """Calls the tool functions directly, to check business logic without MCP in between."""

    mode = "local"

    def __init__(self, settings: Settings):
        self.settings = settings

    async def list_tools(self) -> list[ToolInfo]:
        return list_tools()

    async def call_tool(self, name: str, arguments: dict) -> dict:
        return await asyncio.to_thread(run_tool, self.settings, name, arguments)


class ToolExecutor:
    """Passes every call to the chosen executor and logs how it ran."""

    def __init__(self, inner: LocalExecutor | MCPExecutor):
        self.inner = inner
        self.mode = inner.mode

    async def list_tools(self) -> list[ToolInfo]:
        return await self.inner.list_tools()

    async def call_tool(self, name: str, arguments: dict) -> dict:
        started = time.perf_counter()
        outcome = "ok"
        try:
            return await self.inner.call_tool(name, arguments)
        except Exception as error:
            outcome = type(error).__name__
            raise
        finally:
            elapsed_ms = round((time.perf_counter() - started) * 1000)
            logger.info("tool=%s mode=%s outcome=%s ms=%d", name, self.mode, outcome, elapsed_ms)


@asynccontextmanager
async def open_executor(settings: Settings) -> AsyncIterator[ToolExecutor]:
    if settings.tool_transport == "local":
        yield ToolExecutor(LocalExecutor(settings))
        return
    async with MCPExecutor(settings) as executor:
        yield ToolExecutor(executor)
