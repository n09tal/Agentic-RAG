"""Ask the same questions directly and through MCP, and check that the answers are identical.

    uv run python -m evals.compare_executors            # no Gemini calls
    uv run python -m evals.compare_executors --search   # also search_reviews: 2 embedding requests
"""

import argparse
import asyncio
import sys
import time

from backend.config import get_settings
from backend.mcp.executor import open_executor
from backend.tools.amazon.toolbox import ToolError, ToolUnavailableError

SONY, SENNHEISER = "B0C5ZC7FWR", "B0B95V4ZBW"
CALLS = [
    ("find_products", {"query": "WH-1000XM5"}),
    ("find_products", {"query": "Sony XM5"}),
    ("get_aspect_stats", {"parent_asin": SONY, "aspect": "battery"}),
    ("get_aspect_stats", {"parent_asin": SENNHEISER, "aspect": "battery"}),
    ("get_aspect_stats", {"parent_asin": "B000000000", "aspect": "battery"}),
    ("get_aspect_stats", {"parent_asin": SONY, "aspect": "price"}),
]
SEARCH = ("search_reviews", {"parent_asin": SONY, "query": "too tight", "limit": 3})


def summary(name: str, result: dict | str) -> str:
    if isinstance(result, str):
        return f"error: {result}"
    if name == "find_products":
        return f"{result['status']}: {', '.join(product['parent_asin'] for product in result['products'])}"
    if name == "get_aspect_stats":
        return f"{result['negative']}/{result['labeled_reviews']} complain, {result['status']}"
    return ", ".join(excerpt["review_id"] for excerpt in result["excerpts"])


async def run_calls(mode: str, calls: list[tuple[str, dict]]) -> tuple[list[str], list[tuple[dict | str, float]]]:
    settings = get_settings().model_copy(update={"tool_transport": mode})
    answers = []
    async with open_executor(settings) as tools:
        names = [tool.name for tool in await tools.list_tools()]
        for name, arguments in calls:
            started = time.perf_counter()
            try:
                result = await tools.call_tool(name, arguments)
            except ToolError as error:
                result = str(error)
            answers.append((result, (time.perf_counter() - started) * 1000))
    return names, answers


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Compare direct tool calls with calls through MCP.")
    parser.add_argument("--search", action="store_true", help="also compare search_reviews (2 embedding requests)")
    calls = CALLS + [SEARCH] if parser.parse_args().search else CALLS

    try:
        _, local = asyncio.run(run_calls("local", calls))
        names, through_mcp = asyncio.run(run_calls("mcp", calls))
    except ToolUnavailableError as error:
        sys.exit(str(error))

    print(f"Tools listed by the MCP server: {', '.join(names)}\n")
    different = 0
    for (name, arguments), (local_result, local_ms), (mcp_result, mcp_ms) in zip(calls, local, through_mcp):
        same = local_result == mcp_result
        if name == SEARCH[0]:  # the question is embedded twice, so scores may differ in the last digits
            same = summary(name, local_result) == summary(name, mcp_result)
        different += not same
        print(f"{'same' if same else 'DIFFERENT'}  {name} {arguments}")
        print(f"      {summary(name, mcp_result)}")
        print(f"      local {local_ms:.0f} ms, mcp {mcp_ms:.0f} ms")
    print(f"\n{len(calls) - different} of {len(calls)} calls gave the same answer.")
    sys.exit(1 if different else 0)


if __name__ == "__main__":
    main()
