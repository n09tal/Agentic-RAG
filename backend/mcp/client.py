"""MCP client: starts the tool server as a child process and calls its tools."""

import sys
from pathlib import Path

from mcp import Client, MCPError, StdioServerParameters
from mcp.server import Server

from backend.config import Settings
from backend.tools.amazon.toolbox import ToolError, ToolInfo, ToolUnavailableError

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def server_process(settings: Settings) -> StdioServerParameters:
    """The command that starts the server. A child process does not inherit our settings, so pass them on.

    The tool server gets only the read-only database account, as its DATABASE_URL.
    """
    accounts = {"database_url", "readonly_database_url", "session_database_url", "gemini_api_key"}
    env = {name.upper(): str(value) for name, value in settings.model_dump(exclude=accounts).items()}
    env["DATABASE_URL"] = settings.reader_url
    env["GEMINI_API_KEY"] = settings.gemini_api_key.get_secret_value() if settings.gemini_api_key else ""
    return StdioServerParameters(
        command=sys.executable, args=["-m", "backend.mcp.server"], env=env, cwd=PROJECT_ROOT
    )


class MCPExecutor:
    """Calls the tools through MCP. Every request ends within settings.tool_timeout_seconds."""

    mode = "mcp"

    def __init__(self, settings: Settings, server: StdioServerParameters | Server | None = None):
        self.client = Client(
            server or server_process(settings),
            read_timeout_seconds=settings.tool_timeout_seconds,
            validate_tool_results=False,
        )

    async def __aenter__(self) -> "MCPExecutor":
        try:
            await self.client.__aenter__()
        except Exception as error:
            raise ToolUnavailableError("The tool server did not start.") from error
        return self

    async def __aexit__(self, *exc_info) -> None:
        # Close without passing the caller's exception on: the SDK would wrap it in an ExceptionGroup.
        await self.client.__aexit__(None, None, None)

    async def list_tools(self) -> list[ToolInfo]:
        try:
            result = await self.client.list_tools()
        except MCPError as error:
            raise ToolUnavailableError(f"The tool server did not list its tools: {error}") from error
        return [ToolInfo(name=tool.name, description=tool.description or "", input_schema=tool.input_schema)
                for tool in result.tools]

    async def call_tool(self, name: str, arguments: dict) -> dict:
        try:
            result = await self.client.call_tool(name, arguments)
        except MCPError as error:
            raise ToolUnavailableError(f"The tool server did not answer {name}: {error}") from error
        if result.is_error:
            raise ToolError(" ".join(block.text for block in result.content if block.type == "text"))
        return result.structured_content
