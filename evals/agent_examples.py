"""Ask the agent two questions that need different tools, check its tool choice and answers, and save both runs.

    uv run python -m evals.agent_examples

Uses about 4 Gemini requests and 3 embedding requests, more if an answer has to be corrected.
"""

import asyncio
import json
import sys

from backend.agent.__main__ import ask, show
from backend.agent.state import AgentState, ToolRecord
from backend.config import Settings, get_settings
from backend.llm import MissingApiKeyError
from backend.tools.amazon.toolbox import ToolUnavailableError
from evals.exact_search import RESULTS_DIR

SONY, SENNHEISER = "B0C5ZC7FWR", "B0B95V4ZBW"
# Question, products the user chose, and the successful calls the answer needs.
EXAMPLES = [
    ("Do reviewers mention a tight fit?", [SENNHEISER], {("search_reviews", SENNHEISER)}),
    (
        "Which has a higher complaint rate for comfort? Show examples.",
        [SONY, SENNHEISER],
        {(tool, product) for tool in ("get_aspect_stats", "search_reviews") for product in (SONY, SENNHEISER)},
    ),
]


def summarize(record: ToolRecord) -> dict:
    """Keep ids, counts and errors only: review text must not be committed."""
    result = record.result
    if record.outcome == "error":
        return {"error": result["error"]}
    if record.tool == "search_reviews":
        return {"review_ids": [excerpt["review_id"] for excerpt in result["excerpts"]]}
    if record.tool == "find_products":
        return {"status": result["status"], "products": [product["parent_asin"] for product in result["products"]]}
    return {key: result[key] for key in ("negative", "labeled_reviews", "total_reviews", "complaint_rate", "status")}


def run_entry(settings: Settings, products: list[str], needed: set[tuple[str, str]], state: AgentState) -> dict:
    succeeded = [record for record in state["evidence"] if record.outcome == "ok"]
    done = {(record.tool, record.arguments.get("parent_asin")) for record in succeeded}
    return {
        "question": state["question"],
        "products": products,
        "chose_the_needed_tools": needed <= done,
        "status": state["status"],
        "model_calls": state["model_calls"],
        "problems_in_drafts": state["problems"],
        "corrections": state["revisions"],
        "cited_review_ids": state["cited_review_ids"],
        "tool_calls": [
            {"tool": record.tool, "arguments": record.arguments, "outcome": record.outcome, "result": summarize(record)}
            for record in state["evidence"]
        ],
        "run": {"model": settings.gemini_model, "snapshot_id": settings.snapshot_id,
                "label_version": settings.label_version, "tool_transport": settings.tool_transport},
    }


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    settings = get_settings()
    entries = []
    for question, products, needed in EXAMPLES:
        print(f"\n=== {question}")
        try:
            state = asyncio.run(ask(settings, question, products))
        except (MissingApiKeyError, ToolUnavailableError) as error:
            sys.exit(f"Stopped, nothing saved: {error}")
        show(state)
        if state["status"] in ("failed", "timed_out"):
            sys.exit("\nStopped, nothing saved.")
        entries.append(run_entry(settings, products, needed, state))
        print(f"\nChose the needed tools: {'yes' if entries[-1]['chose_the_needed_tools'] else 'NO'}")
        print(f"Passed every check: {'yes' if state['status'] == 'answered' else 'NO'}")

    path = RESULTS_DIR / f"agent_{settings.snapshot_id}.json"
    path.write_text(json.dumps(entries, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"\nSaved {path}")


if __name__ == "__main__":
    main()
