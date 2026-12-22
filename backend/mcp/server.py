"""MCP server: publishes the toolbox over stdin/stdout so any MCP client can list and call the tools.

The backend starts it as a child process (see client.py); there is no need to run it by hand.
stdout carries only protocol messages, so logs go to stderr.
"""

import asyncio
import json
import logging

from mcp import MCPError, stdio_server
from mcp.server import Server, ServerRequestContext
from mcp.types import (
    INTERNAL_ERROR,
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)

from backend.config import Settings
from backend.tools.amazon.toolbox import ToolError, ToolUnavailableError, list_tools, run_tool


def build_server(settings: Settings) -> Server:
    async def on_list_tools(ctx: ServerRequestContext, params: PaginatedRequestParams | None) -> ListToolsResult:
        return ListToolsResult(tools=[Tool(**tool.model_dump()) for tool in list_tools()])

    async def on_call_tool(ctx: ServerRequestContext, params: CallToolRequestParams) -> CallToolResult:
        try:
            result = await asyncio.to_thread(run_tool, settings, params.name, params.arguments or {})
        except ToolError as error:
            # A normal result marked as an error: the model reads the reason and can correct its call.
            return CallToolResult(content=[TextContent(text=str(error))], is_error=True)
        except ToolUnavailableError as error:
            raise MCPError(INTERNAL_ERROR, str(error)) from error
        return CallToolResult(content=[TextContent(text=json.dumps(result))], structured_content=result)

    return Server("amazon-reviews", on_list_tools=on_list_tools, on_call_tool=on_call_tool)


async def serve(settings: Settings) -> None:
    server = build_server(settings)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="tool server: %(levelname)s %(name)s: %(message)s")
    # Only what the client passed in the environment: reading .env would also give this process
    # the accounts it must not have.
    asyncio.run(serve(Settings(_env_file=None)))


if __name__ == "__main__":
    main()
