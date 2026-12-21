"""Ask the agent one question in the terminal and see which tools it chose.

    uv run python -m backend.agent "Do reviewers mention a tight fit?" --product B0B95V4ZBW
"""

import argparse
import asyncio
import sys

import psycopg

from backend.agent.graph import run_agent
from backend.agent.state import AgentState
from backend.config import Settings, get_settings
from backend.llm import MissingApiKeyError
from backend.mcp.executor import open_executor
from backend.tools.amazon.toolbox import ToolUnavailableError


def product_titles(settings: Settings, parent_asins: list[str]) -> dict[str, str]:
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        rows = conn.execute("SELECT parent_asin, title FROM products WHERE parent_asin = ANY(%s)", (parent_asins,))
        return dict(rows.fetchall())


async def ask(settings: Settings, question: str, parent_asins: list[str]) -> AgentState:
    async with open_executor(settings) as executor:
        return await run_agent(settings, executor, question, product_titles(settings, parent_asins))


def show(state: AgentState) -> None:
    for number, record in enumerate(state["evidence"], start=1):
        print(f"{number}. {record.tool} {record.arguments} -> {record.outcome}, {record.ms} ms")
        if record.outcome != "ok":
            print(f"   {record.result['error']}")
    print(f"Gemini calls: {state['model_calls']}, status: {state['status']}")
    if state["problems"]:
        print(f"Problems found in drafts: {', '.join(state['problems'])}; corrections: {state['revisions']}")
    print(f"\n{state['answer']}")
    for product in state["candidates"]:
        print(f"- {product['parent_asin']}: {product['title']}")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Ask the agent one question.")
    parser.add_argument("question")
    parser.add_argument("--product", action="append", default=[], metavar="PARENT_ASIN",
                        help="a product the user already chose; repeat for a comparison")
    args = parser.parse_args()
    try:
        show(asyncio.run(ask(get_settings(), args.question, args.product)))
    except (MissingApiKeyError, ToolUnavailableError) as error:
        sys.exit(f"Stopped: {error}")


if __name__ == "__main__":
    main()
